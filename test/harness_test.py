import asyncio
from pathlib import Path
import tempfile
import unittest

from alpha.contracts import ROOT
from alpha.harness import discover, describe, resolve_adapter, run_ablation
from alpha.workbench import Workbench, WorkbenchStore


class HarnessTests(unittest.TestCase):
    def test_source_is_never_executed_and_trace_nesting_is_scoped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "workflow.py").write_text(
                'raise RuntimeError("do not import")\n'
                'def plan():\n    return review()\n'
                'def review():\n    return 1\n'
                'graph.add_node("plan", plan)\n'
                'graph.add_node("review", review)\n'
                'graph.add_edge("plan", "review")\n')
            rows = [
                {"id":"root", "traceId":"1", "name":"workflow", "type":"SPAN"},
                {"id":"child", "traceId":"1", "parentObservationId":"root", "name":"review", "type":"GENERATION"},
                {"id":"child", "traceId":"2", "parentObservationId":"root", "name":"unrelated", "type":"SPAN"},
            ]
            result = discover(root, rows)
            source, trace = result["graphs"]
            self.assertTrue(any(e["from"].endswith(":plan") and e["to"].endswith(":review") for e in source["edges"]))
            self.assertEqual(trace["edges"], [{"from":"SPAN:workflow","to":"GENERATION:review"}])
            self.assertEqual(result["adapters"], ["support"])

    def test_discover_adapter_and_generate_ablation_for_opted_in_role(self):
        self.assertIn("examples/adapter/adapter.json", discover(ROOT)["adapters"])
        adapter = resolve_adapter(ROOT, "examples/adapter/adapter.json")
        info = describe(adapter)
        self.assertEqual([c["name"] for c in info["roles"]], ["normalize", "format"])
        self.assertEqual(info["roles"][1]["variant"]["roles"], ["normalize"])
        self.assertIsNone(info["raw_model_variant"])
        with self.assertRaises(ValueError):
            resolve_adapter(ROOT, "../adapter.json")

    def test_paired_experiments_execute_fresh_and_keep_failed_removals_visible(self):
        adapter = resolve_adapter(ROOT, "examples/adapter/adapter.json")
        result = asyncio.run(run_ablation(adapter, roles=["normalize","format"], limit=1, concurrency=2))
        self.assertEqual(result["experiment"]["status"], "complete")
        base, *variants = result["comparisons"]
        self.assertEqual(base["summary"]["pass_rate"], 1.0)
        for row in variants:
            self.assertEqual(row["summary"]["pass_rate"], 0.0)
            self.assertEqual(row["summary"]["errors"], 0)
            self.assertEqual(len(row["paired"]["regressions"]), 1)
            self.assertEqual(row["baseline_executed_removed"], 1)
            self.assertIsNone(row["estimated_cost_usd"])
        self.assertEqual(len(result["experiment"]["frozen_candidates"]), 1)
        self.assertTrue(result["experiment"]["fixture"])
        self.assertEqual(result["observed_baseline"]["edges"], [{"from": "normalize", "to":"format"}])

    def test_workbench_run_requires_trust_and_saves_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkbenchStore(Path(tmp) / "local.sqlite")
            app = Workbench(store, project_root=ROOT, source_only=True)
            payload = {"adapter":"examples/adapter/adapter.json","roles":["normalize"],"limit":1}
            with self.assertRaises(ValueError):
                app.action("/api/harness/run", payload)
            item = app.action("/api/harness/run", {**payload, "trusted":True})
            self.assertEqual(store.get("harness_runs", item["id"])["status"], "complete")
            self.assertEqual(store.index(check_langfuse=False)["harness_runs"][0]["id"], item["id"])

    def test_unsupported_bypass_and_raw_model_rejected(self):
        adapter = resolve_adapter(ROOT, "support")
        self.assertIsNone(next(r for r in describe(adapter)["roles"] if r["name"] == "resolver")["variant"])
        with self.assertRaises(ValueError):
            asyncio.run(run_ablation(adapter, roles=["resolver"]))
        with self.assertRaises(ValueError):
            asyncio.run(run_ablation(adapter, roles=["planner"], include_raw=True))
