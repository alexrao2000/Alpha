import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from alpha import bootstrap as boot
from alpha import langfuse_source as lf
from alpha.methodologies import run_methodology
from alpha.workbench import Workbench, WorkbenchStore


def sample():
    rows = []
    for i in range(6):
        rows.append({"id": "router-" + str(i), "name": "route-model", "type": "GENERATION",
                     "level": "ERROR" if i == 5 else "DEFAULT", "latency": i + 1,
                     "totalUsage": 100 + i, "input": {"task": "Classify"},
                     "output": {"label": "easy"},
                     "metadata": {"decision": {"easy": .4, "medium": .35, "hard": .25}}})
    for i in range(3):
        rows.append({"id": "tool-" + str(i), "name": "lookup-order", "type": "TOOL",
                     "level": "DEFAULT", "output": {"order": {"id": i}}})
    return {"source": "langfuse", "api_version": "v2", "scope": {}, "truncated": False,
            "rows": rows}


class AutoDiscoveryTests(unittest.TestCase):
    def test_repeated_operations_are_scoped_to_the_same_trace(self):
        rows = [
            {"traceId": "a", "name": "planner", "type": "GENERATION"},
            {"traceId": "a", "name": "planner", "type": "GENERATION"},
            {"traceId": "b", "name": "planner", "type": "GENERATION"},
        ]
        self.assertEqual(boot.repeated_operations(rows),
                         [{"name": "planner", "type": "GENERATION", "traces": 1}])
        self.assertEqual(boot.repeated_operations(rows[1:]), [])

    def test_scoped_and_executable(self):
        suite = boot.construct_suite(sample())
        self.assertEqual(suite["operation_count"], 2)
        router, tool = suite["plans"]
        self.assertEqual(router["scope"], {"name": "route-model", "type": "GENERATION"})
        self.assertEqual(tool["scope"], {"name": "lookup-order", "type": "TOOL"})
        self.assertTrue(any(c["kind"] == "decision" for c in router["checks"]))
        self.assertTrue(any(c["field"] == "output.label" for c in router["checks"]))
        self.assertFalse(any(c["kind"] == "decision" for c in tool["checks"]))
        self.assertTrue(any(c["kind"] == "llm" and "arguments" in c["rubric"] for c in tool["checks"]))
        result = asyncio.run(run_methodology(router, sample()))
        self.assertEqual(result["evaluated_rows"], 6)
        self.assertEqual(result["summary"]["counts"]["signal"], 6)
        self.assertGreaterEqual(result["summary"]["counts"]["fail"], 1)
        self.assertEqual(result["judge_attempts"], 0)

    def test_metadata_only_has_no_semantic_or_shape_assumptions(self):
        data = sample()
        for row in data["rows"]:
            for k in ("input", "output", "metadata"):
                row.pop(k, None)
        for plan in boot.construct_suite(data)["plans"]:
            self.assertFalse(any(c["kind"] in ("decision", "llm") for c in plan["checks"]))
            self.assertFalse(any(c["field"].startswith("output") for c in plan["checks"]))

    def test_reads_only_literal_project_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / ".env"
            path.write_text('OTHER_SECRET=private\nLANGFUSE_PUBLIC_KEY="pk-test"\n'
                            "LANGFUSE_SECRET_KEY='sk-test' # comment\n"
                            'LANGFUSE_HOST=https://cloud.langfuse.com\n', encoding="utf-8")
            values = lf.project_env(Path(temp))
            self.assertEqual(values["LANGFUSE_PUBLIC_KEY"], "pk-test")
            self.assertEqual(values["LANGFUSE_SECRET_KEY"], "sk-test")
            self.assertNotIn("OTHER_SECRET", values)
            path.write_text('LANGFUSE_PUBLIC_KEY=pk\nLANGFUSE_SECRET_KEY=${SECRET}\n', encoding="utf-8")
            self.assertEqual(lf.project_env(Path(temp)), {})

    def test_startup_reuses_unchanged_snapshot_and_edited_revision(self):
        with tempfile.TemporaryDirectory() as temp:
            app = Workbench(WorkbenchStore(Path(temp) / "test.sqlite"))
            with patch.object(lf, "configured", return_value=True), \
                 patch.object(lf, "connection_settings", return_value=("https://cloud.langfuse.com", "pk-test", "secret-not-stored")), \
                 patch.object(lf, "import_observations", return_value=sample()):
                first = app.initialize()
                self.assertEqual(first["status"], "ready")
                original = app.store.get("plans", first["plans"][0]["plan_id"])
                changed = {**original["plan"], "title": "My custom routing methodology"}
                edited = app.store.add_plan(changed, original["id"])
                second = app.initialize()
                self.assertEqual(second["snapshot_id"], first["snapshot_id"])
                self.assertEqual(second["plans"][0]["plan_id"], edited["id"])
                self.assertEqual(len(app.store.list("snapshots")), 1)
                result = app.action("/api/bootstrap/run", {"bootstrap_id": second["id"]})
                self.assertEqual(len(result["runs"]), 2)
                self.assertEqual(result["model_calls"], 0)
                self.assertNotIn("secret-not-stored", str(app.store.list("bootstraps")))

    def test_no_credentials_or_data_are_explicit(self):
        with tempfile.TemporaryDirectory() as temp:
            app = Workbench(WorkbenchStore(Path(temp) / "test.sqlite"))
            with patch.object(lf, "configured", return_value=False):
                self.assertEqual(app.initialize()["status"], "unconfigured")
            with patch.object(lf, "configured", return_value=True), \
                 patch.object(lf, "connection_settings", return_value=("https://cloud.langfuse.com", "pk", "sk")), \
                 patch.object(lf, "import_observations", return_value={"rows": []}):
                self.assertEqual(app.initialize()["status"], "empty")
            self.assertEqual(app.store.list("plans"), [])


if __name__ == "__main__":
    unittest.main()
