import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from alpha import bootstrap, langfuse_source, otlp_source
from alpha.workbench import Workbench, WorkbenchStore


TRACE = "f" * 32
ROOT = "a" * 16
CHILD = "b" * 16
START = "1780000000000000100"


def attr(key, field, value):
    return {"key": key, "value": {field: value}}


def export(*spans):
    return {"resourceSpans": [{"resource": {"attributes": [
        attr("secret", "stringValue", "private resource")
    ]}, "scopeSpans": [{"spans": spans}]}]}


def span(span_id=ROOT, **changes):
    return {"traceId": TRACE, "spanId": span_id, "name": "request",
            "startTimeUnixNano": START, "endTimeUnixNano": "1780000000500000100",
            **changes}


class OtlpSourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "traces.jsonl"

    def test_import_normalizes_preserves_parent_and_excludes_content(self):
        child = span(CHILD.upper(), parentSpanId=ROOT.upper(), name="chat",
                     status={"code": 2, "message": "private diagnostics"},
                     events=[{"name": "private event"}], attributes=[
                         attr("gen_ai.request.model", "stringValue", "requested model"),
                         attr("gen_ai.response.model", "stringValue", "used model"),
                         attr("gen_ai.usage.input_tokens", "intValue", "12"),
                         attr("gen_ai.usage.output_tokens", "intValue", 0),
                         attr("gen_ai.input.messages", "stringValue", "private prompt"),
                         attr("gen_ai.output.messages", "stringValue", "private reply"),
                     ])
        self.path.write_text(json.dumps(export(span(), child), indent=2))
        snapshot = otlp_source.import_traces(self.path)
        self.assertEqual(snapshot["source"], "otlp")
        self.assertFalse(snapshot["content_included"])
        self.assertNotIn("private", json.dumps(snapshot))
        root, model = snapshot["rows"]
        self.assertTrue(root["isRootObservation"])
        self.assertEqual(root["type"], "SPAN")
        self.assertEqual(model, {"id": f"{TRACE}:{CHILD}", "traceId": TRACE,
            "parentObservationId": root["id"], "isRootObservation": False, "level": "ERROR",
            "name": "chat", "type": "GENERATION", "model": "used model",
            "startTime": "2026-05-28T20:26:40.000000100Z",
            "endTime": "2026-05-28T20:26:40.500000100Z", "latency": .5,
            "inputUsage": 12, "outputUsage": 0, "totalUsage": 12})

    def test_jsonl_limits_distinct_spans_without_fabricating_metrics(self):
        tool = span(CHILD, attributes=[attr("gen_ai.operation.name", "stringValue", "execute_tool"),
                                       attr("gen_ai.usage.input_tokens", "intValue", "8")],
                    endTimeUnixNano=None)
        first = json.dumps(export(span()))
        self.path.write_text(f"{first}\n\n{first}\n{json.dumps(export(tool))}\n")
        limited = otlp_source.import_traces(self.path, limit=1)
        self.assertTrue(limited["truncated"])
        self.assertEqual([row["type"] for row in limited["rows"]], ["TOOL"])
        complete = otlp_source.import_traces(self.path, limit=2)
        self.assertFalse(complete["truncated"])
        self.assertEqual(complete["rows"][1]["type"], "TOOL")
        self.assertEqual(complete["rows"][1]["inputUsage"], 8)
        for key in ("totalUsage", "totalCost", "outputUsage", "latency"):
            self.assertNotIn(key, complete["rows"][1])

    def test_rejects_unreadable_oversized_and_malformed_exports(self):
        with self.assertRaisesRegex(ValueError, "Check the path and permissions"):
            otlp_source.import_traces(self.path)
        for body, error in (("{}", "resourceSpans"),
                            ('{"resourceSpans":[]}\n{typo', "line 2"),
                            (json.dumps(export(span(span_id="0000000000000000"))), "nonzero")):
            with self.subTest(error=error):
                self.path.write_text(body)
                with self.assertRaisesRegex(ValueError, error):
                    otlp_source.import_traces(self.path)
        with patch.object(otlp_source, "MAX_FILE_BYTES", 2):
            with self.assertRaisesRegex(ValueError, "smaller export"):
                otlp_source.import_traces(self.path)

    def test_discovery_runs_and_refreshes_without_langfuse_or_model(self):
        self.path.write_text("")
        store = WorkbenchStore(self.path.with_suffix(".sqlite"))
        app = Workbench(store, otel_file=self.path)
        app.startup_options["semantic"] = True
        with patch.object(langfuse_source, "configured", side_effect=AssertionError), \
             patch.object(langfuse_source, "connection_settings", side_effect=AssertionError), \
             patch.object(langfuse_source, "import_observations", side_effect=AssertionError):
            self.assertNotEqual(bootstrap.default_database(self.path),
                                bootstrap.default_database(self.path.with_name("other.jsonl")))
            self.assertEqual(app.initialize()["status"], "empty")
            spans = [span(f"{i:016x}", status={"code": 2} if i == 1 else {}) for i in range(1, 6)]
            self.path.write_text(json.dumps(export(*spans)))
            ready = app.action("/api/bootstrap/refresh", {})
            self.assertEqual(ready["status"], "ready")
            self.assertFalse(ready["content_included"])
            self.assertEqual(ready["observation_count"], 5)
            plan = store.get("plans", ready["plans"][0]["plan_id"])["plan"]
            self.assertEqual({check["field"] for check in plan["checks"]}, {"latency", "level"})
            result = app.action("/api/bootstrap/run", {"bootstrap_id": ready["id"]})
            self.assertEqual(result["model_calls"], 0)
            self.assertEqual(result["runs"][0]["summary"]["measured"], 10)
            self.assertEqual(app.initialize()["snapshot_id"], ready["snapshot_id"])
