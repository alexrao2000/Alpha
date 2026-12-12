import asyncio
import tempfile
import unittest
from pathlib import Path

from alpha.meta_evaluation import (reference_set, groups, components, optimize,
                                  compare_holdout, predict, semantic_checks)
from alpha.methodologies import validate_plan
from alpha.workbench import Workbench, WorkbenchStore


def baseline():
    return validate_plan({"title": "Output", "checks": [
        {"id": "output", "label": "Output present", "kind": "required", "field": "output"}]})


def dataset(prefix, n=80, *, reverse=False):
    rows, labels = [], []
    for i in range(n * 2):
        problem = i >= n
        key = f"{prefix}-{i}"
        # Test mechanics only; the artificial rule is intentionally separable.
        count = 3 if problem != reverse else 0
        rows.append({"id": key, "traceId": key, "output": "response",
                     "metadata": {"correction_count": count}, "latency": 1})
        labels.append({"observation_id": key, "problem": problem,
                       "reason": "Authored reference"})
    return {"source": "synthetic-test", "rows": rows}, labels


class MetaEvaluationTests(unittest.TestCase):
    def test_detects_gap_and_freezes_candidate(self):
        data, labels = dataset("discovery", 8)
        cases = reference_set(data, labels)
        result = optimize(baseline(), cases, ["metadata.correction_count"])
        self.assertIsNotNone(result["candidate"])
        self.assertEqual(result["baseline"]["recall"], 0)
        self.assertEqual(result["trials"][0]["score"]["recall"], 1)
        self.assertEqual(result["trials"][0]["score"]["false_alarm_rate"], 0)
        self.assertEqual(len(result["candidate"]["checks"]), 2)
        hold, refs = dataset("holdout")
        comparison = compare_holdout(baseline(), result["candidate"], reference_set(hold, refs))
        self.assertEqual(comparison["status"], "validated")
        self.assertEqual(comparison["problem_units_with_new_detection"], 80)
        self.assertLess(comparison["acceptable_regression_upper"], .05)
        self.assertEqual(comparison["candidate_sha256"], result["candidate_sha256"])
        scripted = compare_holdout(baseline(), result["candidate"], reference_set(hold, refs), scripted=True)
        self.assertEqual(scripted["status"], "scripted")

    def test_reversed_holdout_rejects_and_small_sample_inconclusive(self):
        data, labels = dataset("discovery", 8)
        selected = optimize(baseline(), reference_set(data, labels), ["metadata.correction_count"])["candidate"]
        small, small_labels = dataset("small", 3)
        self.assertEqual(compare_holdout(baseline(), selected, reference_set(small, small_labels))["status"],
                         "inconclusive")
        opposite, opposite_labels = dataset("opposite", 8, reverse=True)
        self.assertEqual(compare_holdout(baseline(), selected, reference_set(opposite, opposite_labels))["status"],
                         "rejected")

    def test_unavailable_is_not_clear_and_human_not_reference(self):
        p = validate_plan({"title": "Test", "checks": [
            {"id": "x", "label": "Numeric", "kind": "max", "field": "missing", "value": 1},
            {"id": "h", "label": "Human", "kind": "human", "rubric": "Quality"}]})
        self.assertEqual(predict(p, {"id": "r"})[0], "abstain")
        data, labels = dataset("d", 2)
        with self.assertRaises(ValueError):
            reference_set(data, labels[:2])
        with self.assertRaises(ValueError):
            reference_set(data, labels + [labels[0]])
        with self.assertRaises(ValueError):
            optimize(baseline(), reference_set(data, labels), ["traceId"])

    def test_linked_groups_do_not_inflate_unit_counts(self):
        data, labels = dataset("d", 3)
        for row in data["rows"]:
            row["sessionId"] = "shared"
        cases = reference_set(data, labels)
        self.assertEqual(len(components(cases)), 1)
        self.assertIn("sessionId:shared", groups(cases))

    def test_semantic_proposals_use_only_selected_discovery_fields(self):
        data, labels = dataset("d", 3)
        data["rows"][0]["private"] = "PRIVATE_VALUE"
        class Backend:
            model = "scripted"
            async def complete(self, **kwargs):
                self.prompt = kwargs["prompt"]
                return {"output": {"checks": [{"kind": "max", "field": "metadata.correction_count",
                                                "value_json": "1", "reason": "Candidate"}]}, "usage": None}
        backend = Backend()
        result = asyncio.run(semantic_checks(baseline(), reference_set(data, labels),
                                             ["metadata.correction_count"], backend))
        self.assertNotIn("PRIVATE_VALUE", backend.prompt)
        self.assertEqual(result["checks"][0]["value"], 1)


class CycleTests(unittest.TestCase):
    def test_persisted_frozen_holdout_and_reuse_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            store = WorkbenchStore(Path(directory) / "workbench.sqlite")
            app = Workbench(store)
            demo = app.action("/api/cycle/demo", {})
            data = {**demo, "reference_attested": True}
            frozen = app.action("/api/cycle/discover", data)
            self.assertEqual(frozen["status"], "frozen")
            self.assertNotIn("holdout_labels", frozen)
            self.assertNotIn("holdout", frozen)
            with self.assertRaises(ValueError):
                app.action("/api/cycle/discover", data)
            reopened = Workbench(WorkbenchStore(store.path))
            evaluated = reopened.action("/api/cycle/validate", {"cycle_id": frozen["id"]})
            self.assertEqual(evaluated["status"], "scripted")
            self.assertEqual(evaluated["candidate_sha256"], frozen["candidate_sha256"])
            with self.assertRaises(ValueError):
                reopened.action("/api/cycle/validate", {"cycle_id": frozen["id"]})
            with self.assertRaises(ValueError):
                reopened.action("/api/cycle/adopt", {"cycle_id": frozen["id"]})

    def test_cross_snapshot_shared_task_units_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Workbench(WorkbenchStore(Path(directory) / "workbench.sqlite"))
            demo = app.action("/api/cycle/demo", {})
            demo["discovery_labels"][0]["unit"] = "same-task"
            demo["holdout_labels"][0]["unit"] = "same-task"
            with self.assertRaisesRegex(ValueError, "overlap"):
                app.action("/api/cycle/discover", {**demo, "reference_attested": True})


if __name__ == "__main__":
    unittest.main()
