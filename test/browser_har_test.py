"""Synthetic capture fixtures exercise the importer without any real session data."""

import base64
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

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
