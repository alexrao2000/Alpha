import asyncio
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

from alpha.langfuse_source import import_observations, normalize
from alpha.methodologies import run_methodology, validate_plan, suggest_plan, starter_plan, record_human
from alpha.workbench import WorkbenchStore, Workbench, sample_snapshot


class LangfuseTests(unittest.TestCase):
    def test_cursor_follows_empty_pages_and_bounds_query(self):
        requests = []
        def fetch(path, params):
            requests.append((path, params))
            if len(requests) == 1:
                return {"data": [], "meta": {"cursor": "next"}}
            return {"data": [{"id": "a", "traceId": "t", "input": '{"question":"Hi"}',
                              "output": '{"answer":"Hello"}', "latency": 1}], "meta": {"cursor": "more"}}
        result = import_observations(limit=1, include_content=True, fetch=fetch,
                                     now=datetime(2026, 12, 1, tzinfo=timezone.utc))
        self.assertTrue(result["truncated"])
        self.assertEqual(requests[0][0], "/api/public/v2/observations")
        self.assertEqual(requests[1][1]["cursor"], "next")
        self.assertIn("fromStartTime", requests[0][1])
        self.assertEqual(result["rows"][0]["output"], {"answer": "Hello"})

    def test_no_content_without_opt_in_and_v1_pagination(self):
        calls = []
        def fetch(path, params):
            calls.append(params)
            return {"data": [{"id": str(params["page"]), "output": "private",
                              "usage": {"total": 10}}], "meta": {"totalPages": 2}}
        result = import_observations(api_version="v1", limit=5, fetch=fetch)
        self.assertEqual(len(calls), 2)
        self.assertFalse(result["truncated"])
        self.assertNotIn("output", result["rows"][0])
        self.assertEqual(result["rows"][0]["totalUsage"], 10)

    def test_repeated_cursor_rejected(self):
        with self.assertRaises(ValueError):
            import_observations(fetch=lambda path, params: {"data": [], "meta": {"cursor": "repeat"}})

    def test_old_observation_latency(self):
        row = normalize({"id": "a", "startTime": "2026-12-01T00:00:00Z",
                         "endTime": "2026-12-01T00:00:02Z"})
        self.assertEqual(row["latency"], 2)


def test_plan():
    return {"title": "Support quality", "description": "Test captured outputs", "scope": {},
            "checks": [
                {"id": "output", "label": "Output", "kind": "required", "field": "output"},
                {"id": "latency", "label": "Latency", "kind": "max", "field": "latency", "value": 3},
                {"id": "confidence", "label": "Decision uncertainty", "kind": "decision", "field": "metadata.decision"},
                {"id": "review", "label": "Review", "kind": "human", "rubric": "Answer is helpful."}
            ]}


class EvaluationTests(unittest.TestCase):
    def test_statuses_separate_and_manual_review(self):
        result = asyncio.run(run_methodology(test_plan(), sample_snapshot()))
        self.assertEqual(result["summary"]["counts"], {"pass": 4, "fail": 2, "clear": 1,
                                                       "signal": 1, "unavailable": 1, "pending": 3})
        signal = next(x for x in result["results"] if x["status"] == "signal")
        self.assertEqual(signal["decision"]["recommended_choice"], "easy")
        self.assertAlmostEqual(result["summary"]["pass_rate"], 4 / 6)
        updated = record_human(result, "sample-1", "review", "pass", "Answer addresses question.")
        self.assertEqual(updated["summary"]["measured"], 7)
        with self.assertRaises(ValueError):
            record_human(result, "sample-1", "output", "fail", "Cannot override.")

    def test_missing_scope_and_invalid_values(self):
        plan = {"title": "Check", "checks": [{"id": "a", "label": "Check", "kind": "equals",
                                             "field": "missing", "value": 1}]}
        result = asyncio.run(run_methodology(plan, sample_snapshot()))
        self.assertEqual(result["summary"]["counts"], {"unavailable": 3})
        self.assertIsNone(result["summary"]["pass_rate"])
        plan["checks"][0].update(kind="max", value=True)
        with self.assertRaises(ValueError):
            validate_plan(plan)

    def test_judge_budget(self):
        class Backend:
            model = "scripted"
            calls = 0
            async def complete(self, **kw):
                self.calls += 1
                return {"output": {"verdict": "pass", "reason": "Scripted"}, "usage": None}
        backend = Backend()
        plan = {"title": "Judge", "checks": [{"id": "j", "label": "Judge", "kind": "llm",
                                              "rubric": "Check relevance"}]}
        result = asyncio.run(run_methodology(plan, sample_snapshot(), backend=backend, max_judgments=1))
        self.assertEqual(backend.calls, 1)
        self.assertEqual(result["summary"]["counts"], {"pass": 1, "unavailable": 2})
        self.assertEqual(result["judge_attempts"], 1)

    def test_suggestion_produces_editable_plan(self):
        class Backend:
            model = "scripted"
            async def complete(self, **kwargs):
                self.prompt = kwargs["prompt"]
                return {"output": {"title": "New", "description": "Draft", "checks": [
                    {"id": "a", "label": "Latency", "kind": "max", "field": "latency",
                     "value_json": "3", "rubric": "", "observation_name": "support"}]}, "usage": None}
        backend = Backend()
        result = asyncio.run(suggest_plan(sample_snapshot(), "Improve latency", backend))
        self.assertNotIn("Where is my order?", backend.prompt)
        self.assertEqual(result["plan"]["checks"][0]["scope"], {"name": "support"})
        result["plan"]["checks"][0]["value"] = 2
        self.assertEqual(validate_plan(result["plan"])["checks"][0]["value"], 2)
        self.assertGreater(len(starter_plan(sample_snapshot())["checks"]), 0)


class StoreTests(unittest.TestCase):
    def test_workbench_revision_and_run_persistence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.sqlite"
            app = Workbench(WorkbenchStore(path))
            snapshot = app.action("/api/snapshot/demo", {})
            plan = app.action("/api/plan/save", {"plan": test_plan()})
            result = app.action("/api/run", {"snapshot_id": snapshot["id"], "plan_id": plan["id"]})
            changed = test_plan()
            changed["checks"][1]["value"] = 4
            revision = app.action("/api/plan/save", {"plan": changed, "parent": plan["id"]})
            self.assertEqual(revision["revision"], 2)
            self.assertEqual(revision["family"], plan["family"])
            store = WorkbenchStore(path)
            self.assertEqual(store.get("plans", plan["id"])["plan"]["checks"][1]["value"], 3)
            self.assertEqual(store.get("runs", result["id"])["methodology"]["checks"][1]["value"], 3)
            review = app.action("/api/review", {"run_id": result["id"], "observation_id": "sample-1",
                                                "check_id": "review", "status": "pass", "reason": "Looks good"})
            self.assertEqual(review["summary"]["measured"], 7)
            self.assertEqual(len(store.index()["runs"]), 1)
            with self.assertRaises(ValueError):
                app.action("/api/run", {"snapshot_id": snapshot["id"], "plan_id": plan["id"],
                                       "max_judgments": 1})


if __name__ == "__main__":
    unittest.main()
