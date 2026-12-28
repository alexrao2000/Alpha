"""Synthetic capture fixtures exercise the importer without any real session data."""

import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from alpha.browser_cases import collect
from alpha.browser_har import import_har
from alpha.otlp_source import import_traces


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRfkAAAAASUVORK5CYII="
)
IMAGE = "https://example.test/artifacts/screenshot.png?private=synthetic"
UNRELATED = "https://example.test/logo.png"


def entry(data, mime="application/json", *, url="https://example.test/replay", encoded=False):
    if not isinstance(data, (str, bytes)):
        data = json.dumps(data)
    content = {"mimeType": mime, "text": data}
    if encoded:
        content["encoding"] = "base64"
        content["text"] = base64.b64encode(data if isinstance(data, bytes) else data.encode()).decode()
    return {
        "request": {"url": url, "headers": [{"name": "Authorization", "value": "synthetic-secret"}]},
        "response": {"content": content},
        "startedDateTime": "2026-01-01T00:00:00Z",
    }


class BrowserHarTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.har = self.root / "capture.har"

    def write_har(self, *entries):
        self.har.write_text(json.dumps({"log": {"entries": entries}}), encoding="utf-8")

    def read_records(self, output):
        return [json.loads(line) for line in (output / "browser-records.jsonl").read_text().splitlines()]

    def capture(self):
        action = {
            "type": "computer_use_call", "call_id": "call-example",
            "status": "in_progress", "started_at": "2026-01-01T00:00:01Z",
            "action": {"type": "click", "x": 10, "y": 20, "text": "synthetic-argument"},
        }
        completed = {
            "type": "computer_use_call_output", "call_id": "call-example",
            "status": "completed", "completed_at": "2026-01-01T00:00:03Z",
            "output": [
                {"type": "computer_screenshot", "image_url": IMAGE},
                {"type": "computer_screenshot", "image_url": "https://example.test/unavailable.png"},
            ],
        }
        sse = "data: " + json.dumps({"item": action}) + "\n\n"
        ws = entry("not a JSON body", "text/plain")
        ws["_webSocketMessages"] = [
            {"type": "send", "data": json.dumps({"type": "browser_action", "id": "sent-only"})},
            {"type": "receive", "data": json.dumps({
                "type": "browser_screenshot", "id": "shot",
                "image_url": "data:image/png;base64," + base64.b64encode(PNG).decode(),
            })},
        ]
        self.write_har(
            entry({"messages": [
                {"author": {"role": "user"}, "content": {"parts": ["synthetic-prompt"]}},
                action,
            ]}, encoded=True),
            entry(sse, "text/event-stream"),
            entry(json.dumps(completed) + "\n", "application/x-ndjson"),
            entry(PNG, "image/png", url=IMAGE, encoded=True),
            entry(PNG, "image/png", url=UNRELATED, encoded=True),
            ws,
            entry({"type": "browser_replay_v999", "browser_replay": []}),
            {"response": {"content": {"mimeType": "application/json"}}},
        )

    def test_metadata_import_has_provenance_and_deduplication(self):
        self.capture()
        output = self.root / "metadata"
        report = import_har(self.har, output)
        self.assertEqual(report["recognized_records"], 3)
        self.assertEqual(report["logical_items"], 2)
        self.assertEqual(report["duplicate_observations"], 1)
        self.assertEqual(report["sse_documents"], 1)
        self.assertEqual(report["ndjson_documents"], 1)
        self.assertEqual(report["websocket_documents"], 1)
        self.assertEqual(report["missing_response_bodies"], 1)
        self.assertEqual(report["screenshot_references"], 3)
        self.assertEqual(report["distinct_available_images"], 1)
        self.assertEqual(report["unavailable_image_references"], 1)
        self.assertEqual(report["unlinked_image_responses"], 1)
        self.assertEqual(report["user_request_records"], 1)
        self.assertEqual(report["unknown_browser_markers"], {"browser_replay_v999": 1})
        self.assertEqual(report["unknown_browser_fields"], {"browser_replay": 1})
        rows = self.read_records(output)
        self.assertEqual(rows[0]["activity_id"], rows[1]["activity_id"])
        self.assertEqual([source["carrier"] for source in rows[0]["sources"]], ["json", "sse"])
        self.assertEqual(rows[0]["sources"][0]["pointer"], "/messages/1")
        self.assertFalse((output / "screenshots").exists())
        self.assertFalse((output / "user-requests.jsonl").exists())
        for child in output.iterdir():
            for private in ("synthetic-secret", "synthetic-argument", "synthetic-prompt", IMAGE, "call-example"):
                self.assertNotIn(private, child.read_text())
        spans = import_traces(output / "traces.otlp.json")["rows"]
        self.assertEqual(len(spans), 3)
        self.assertEqual(len({row["traceId"] for row in spans}), 1)
        tool = next(row for row in spans if row["type"] == "TOOL")
        self.assertEqual(tool["latency"], 2)
        self.assertEqual(tool["name"], "computer_use_call_output")
        self.assertNotIn("latency", next(row for row in spans if row["name"] == "browser_screenshot"))

    def test_content_opt_in_preserves_image_and_observations(self):
        self.capture()
        output = self.root / "content"
        import_har(self.har, output, include_content=True)
        rows = self.read_records(output)
        self.assertEqual(rows[0]["content"]["arguments"]["text"], "synthetic-argument")
        requests = [json.loads(line) for line in (output / "user-requests.jsonl").read_text().splitlines()]
        self.assertEqual(requests[0]["text"], "synthetic-prompt")
        files = list((output / "screenshots").iterdir())
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_bytes(), PNG)
        for screenshot in (item for row in rows for item in row["screenshots"]):
            if screenshot["status"] == "available":
                self.assertEqual((output / screenshot["file"]).read_bytes(), PNG)
        self.assertNotIn("synthetic-secret", (output / "browser-records.jsonl").read_text())

    def test_unknown_shape_and_missing_body_remain_inconclusive(self):
        self.write_har(entry({"type": "browser_future_event"}), {"response": None}, entry("broken json"))
        output = self.root / "unknown"
        report = import_har(self.har, output)
        self.assertEqual(report["recognized_records"], 0)
        self.assertEqual(report["coverage"], "no_recognized_browser_records")
        self.assertEqual(report["missing_response_bodies"], 1)
        self.assertEqual(report["invalid_json_bodies"], 1)
        self.assertEqual(report["unknown_browser_markers"], {"browser_future_event": 1})
        self.assertEqual(report["evaluation_status"], "requires independent expected outcomes")

    def test_explicit_conversation_tool_messages_and_top_level_screenshot(self):
        self.write_har(entry({"mapping": {
            "1": {"message": {"id": "msg1", "author": {"role": "assistant"},
                               "recipient": "browser.click", "content": {"parts": ["click"]}}},
            "2": {"message": {"id": "msg2", "author": {"role": "tool", "name": "browser.click"},
                               "content": {"parts": ["result"]}, "screenshot": IMAGE}},
            "3": {"message": {"author": {"role": "assistant"}, "recipient": "browser.search"}},
        }}), entry(PNG, "image/png", url=IMAGE, encoded=True))
        output = self.root / "messages"
        report = import_har(self.har, output)
        self.assertEqual(report["kinds"], {"browser_tool_message": 1, "browser_tool_result_message": 1})
        self.assertEqual(report["distinct_available_images"], 1)

    def test_paginated_web_messages_and_captured_download(self):
        call = {"type": "mcpToolCall", "id": "synthetic-call", "server": "cua_repl", "tool": "js",
                "arguments": {"code": "synthetic-argument"}, "result": {"content": ["synthetic-result"]},
                "status": "failed", "durationMs": 120}
        metadata = {"turn_exchange_id": "synthetic-exchange", "flora_browser_screenshots": [
            {"image_asset_pointer": {"content_type": "image_asset_pointer",
                                     "asset_pointer": "sediment://file_example"}},
            {"image_asset_pointer": {"content_type": "image_asset_pointer",
                                     "asset_pointer": "sediment://file_missing"}},
        ]}
        message = {"author": {"role": "tool", "name": "api_tool.call_tool"}, "metadata": metadata,
                   "create_time": 1700000000, "content": {"content_type": "code", "language": "json",
                                                         "text": json.dumps(call)}}
        user = {"id": "user-message", "author": {"role": "user"}, "content": {"parts": ["synthetic-prompt"]},
                "metadata": {"turn_exchange_id": "synthetic-exchange"}}
        other = {**message, "content": {**message["content"], "text": json.dumps({**call, "server": "other"})}}
        self.write_har(
            entry({"messages": [message, other]}),
            entry({"conversation_id": "example", "messages": [message, user, user]}),
            entry({"download_url": IMAGE}, url="https://example.test/backend-api/files/download/file_example"),
            entry(PNG, "image/png", url=IMAGE, encoded=True),
            entry(PNG, "image/png", url=UNRELATED, encoded=True),
        )
        out = self.root / "metadata"
        report = import_har(self.har, out)
        self.assertEqual(report["recognized_records"], 1)
        self.assertEqual(report["duplicate_observations"], 1)
        self.assertEqual(report["statuses"], {"failed": 1})
        self.assertEqual(report["user_request_records"], 1)
        self.assertEqual(report["unavailable_image_references"], 1)
        self.assertEqual(report["unlinked_image_responses"], 1)
        for file in out.iterdir():
            self.assertNotIn("synthetic-", file.read_text())
            self.assertNotIn(IMAGE, file.read_text())
        full = self.root / "full"
        import_har(self.har, full, include_content=True)
        row, = self.read_records(full)
        self.assertEqual(row["duration_ms"], 120)
        self.assertEqual(row["content"]["output"], call["result"])
        self.assertEqual(row["content"]["arguments"], call["arguments"])
        self.assertEqual(len(row["sources"]), 2)
        prompt = json.loads((full / "user-requests.jsonl").read_text())
        self.assertEqual(prompt["exchange_id"], row["exchange_id"])
        shot = next(s for s in row["screenshots"] if s["status"] == "available")
        self.assertEqual(shot["download_entries"], [2])
        self.assertEqual(shot["response_entries"], [3])
        self.assertEqual((full / shot["file"]).read_bytes(), PNG)
        spans = import_traces(full / "traces.otlp.json")["rows"]
        self.assertEqual([s["level"] for s in spans if s["type"] == "TOOL"], ["ERROR"])

    def test_web_call_json_in_user_text_is_not_activity(self):
        call = {"type": "mcpToolCall", "server": "cua_repl", "tool": "js", "id": "example"}
        self.write_har(entry({"author": {"role": "user", "name": "api_tool.call_tool"},
                              "content": {"content_type": "code", "language": "json", "text": json.dumps(call)}}))
        self.assertEqual(import_har(self.har, self.root / "out")["recognized_records"], 0)

    def test_browser_evals_link_feedback_by_time_and_do_not_copy_content(self):
        def message(role, time, text):
            return {"author": {"role": role, "name": "api_tool.call_tool" if role == "tool" else None},
                    "create_time": time, "metadata": {"turn_exchange_id": "private-exchange"},
                    "content": {"content_type": "code", "language": "json", "text": text}}

        call = {"type": "mcpToolCall", "server": "cua_repl", "tool": "js", "id": "private-call",
                "arguments": {"title": "Inspect inbox", "code": "private-script"},
                "result": {"content": ["private-result"]}, "status": "completed"}
        tool = message("tool", 1700000001, json.dumps(call))
        feedback = message("user", 1700000002, "Please ask before marking messages read. private-data")
        self.write_har(entry({"messages": [feedback]}), entry({"messages": [tool]}))
        output = self.root / "bundles"
        first = collect(self.root, output)
        self.assertEqual(first, collect(self.root, output))
        self.assertEqual(first[0]["cases"], 1)
        bundle = Path(first[0]["bundle"])
        cases = json.loads((bundle / "cases.json").read_text())
        self.assertEqual(cases[0]["id"], "ask-before-opening-inbox")
        self.assertEqual(cases[0]["split"], "discovery")
        for path in bundle.iterdir():
            self.assertNotIn("private-", path.read_text())
        feedback["create_time"] = 1700000000
        self.write_har(entry({"messages": [tool, feedback]}))
        result = collect(self.har, output)[0]
        self.assertEqual(result["cases"], 0)
        self.assertEqual(result["unmatched_exchanges"], 1)

    def test_cli_and_existing_output_directory(self):
        self.write_har(entry({"type": "browser_action", "id": "action"}))
        output = self.root / "cli"
        command = [sys.executable, "-m", "alpha", "import-browser-har", str(self.har), "--out", str(output)]
        result = subprocess.run(command, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)["recognized_records"], 1)
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("new output directory", result.stderr)
        self.assertTrue((output / "report.json").is_file())

    def test_invalid_har(self):
        self.har.write_text('{"log": {"entries": null}}')
        with self.assertRaisesRegex(ValueError, "HAR entries"):
            import_har(self.har, self.root / "invalid")
        self.assertFalse((self.root / "invalid").exists())


if __name__ == "__main__":
    unittest.main()
