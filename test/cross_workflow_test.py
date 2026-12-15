import json
from copy import deepcopy
import unittest

from alpha.cross_workflow import annotation_key, annotate, discover, test_reuse


def turn(key, request, output, start, *, flow=None, **changes):
    return {"id": key, "flow": flow or key, "run_id": "run-" + key,
            "partition": "holdout", "started_ms": start, "finished_ms": start + 2,
            "valid_until_ms": start + 100, "scope_key": "tenant-a/principal-a",
            "dependency_key": "snapshot-1", "contract_key": "revenue-v1",
            "read_only": True, "request": request, "output": output, "tokens": 100,
            **changes}


def fixture():
    data = {"version": 1, "turns": [
        turn("first", "total Q3 revenue", 42, 10),
        turn("exact", "total Q3 revenue", 42, 20),
        turn("semantic", "sum third-quarter sales", 42, 30),
        turn("wrong", "sum third-quarter net revenue", 37, 40)]}
    index = {"version": 1, "annotator": "fixture", "entries": {
        annotation_key(t): {"operation": "aggregate", "tags": ["q3", "revenue"]}
        for t in data["turns"]}}
    refs = {"reference_attested": True, "cases": [
        {"target_id": "exact", "unit": "same-source-family", "expected": 42},
        {"target_id": "semantic", "unit": "same-source-family", "expected": 42},
        {"target_id": "wrong", "unit": "same-source-family", "expected": 37}]}
    return data, index, refs


class Backend:
    model = "fixture"

    def __init__(self):
        self.prompts = []

    async def complete(self, *, schema, prompt):
        self.prompts.append(prompt)
        return {"output": {"operation": "Aggregate", "tags": [" Revenue ", "Q3"]},
                "usage": {"input_tokens": 2, "output_tokens": 1}}


class CrossWorkflowTests(unittest.IsolatedAsyncioTestCase):
    async def test_semantic_reuse_catches_extra_matches_and_regressions(self):
        data, index, refs = fixture()
        report = discover(data, index)
        result = await test_reuse(data, index, report, refs)
        self.assertEqual(result["comparisons"]["exact"]["reuse_hits"], 1)
        self.assertEqual(result["comparisons"]["semantic"]["reuse_hits"], 3)
        self.assertEqual(result["comparisons"]["semantic"]["gross_tokens_saved"], 300)
        self.assertEqual(result["comparisons"]["semantic"]["assessment"]["quality"], 2 / 3)
        self.assertEqual(result["comparisons"]["semantic"]["assessment"]["regressed_units"], 1)
        self.assertEqual(result["mode"], "recorded_substitution")
        self.assertIsNone(result["comparisons"]["semantic"]["arm_elapsed_ms"])

    def test_reuse_requires_prior_completion_and_matching_trusted_context(self):
        data, index, _ = fixture()
        target = turn("target", "total Q3 revenue", 42, 60)
        for change in (
            {"scope_key": "tenant-b"}, {"dependency_key": "snapshot-2"},
            {"contract_key": "other"}, {"partition": "discovery"},
            {"read_only": False}, {"flow": "target"},
            {"finished_ms": 60}, {"valid_until_ms": 59},
            {"output": None}):
            with self.subTest(change=change):
                source = turn("source", "total Q3 revenue", 42, 50)
                source.update(change)
                raw = {"version": 1, "turns": [source, target]}
                report = discover(raw, index)
                match = next(r for r in report["matches"] if r["target_id"] == "target")
                self.assertIsNone(match["exact"])
                self.assertIsNone(match["semantic"])

    async def test_annotations_are_request_only_cached_and_budgeted(self):
        data, _, _ = fixture()
        data["turns"][0]["output"] = "PRIVATE_COMPLETED_RESULT"
        backend = Backend()
        blank = {"version": 1, "annotator": backend.model, "entries": {}}
        result = await annotate(data, blank, backend, max_calls=1)
        self.assertEqual(len(backend.prompts), 1)
        self.assertNotIn("PRIVATE_COMPLETED_RESULT", backend.prompts[0])
        self.assertEqual(result["cache_hits"], 1)
        self.assertEqual(result["unannotated"], 2)
        self.assertEqual(result["accounting"]["attempted_calls"], 1)
        second = await annotate(data, result["index"], backend, max_calls=2)
        self.assertEqual(second["unannotated"], 0)
        self.assertEqual(len(backend.prompts), 3)
        self.assertEqual(second["accounting"]["attempted_calls"], 2)

    async def test_live_adapter_receives_replacement_but_not_target_output_or_reference(self):
        data, index, refs = fixture()
        calls = []
        async def replay(target, replacement):
            calls.append((deepcopy(target), deepcopy(replacement)))
            self.assertNotIn("output", target)
            self.assertNotIn("expected", target)
            value = 37 if target["id"] == "wrong" else 42
            return {"output": replacement["output"] if replacement else value,
                    "tokens": 3 if replacement else 100}
        result = await test_reuse(data, index, discover(data, index), refs, replay=replay, trials=2)
        self.assertEqual(result["mode"], "live_adapter")
        self.assertEqual(len(calls), 18)
        self.assertEqual(result["comparisons"]["semantic"]["gross_tokens_saved"], 582)

    async def test_frozen_report_and_reference_boundaries(self):
        data, index, refs = fixture()
        report = discover(data, index)
        report["matches"][0]["semantic"] = {"source_id": "wrong", "similarity": 1}
        with self.assertRaisesRegex(ValueError, "Frozen"):
            await test_reuse(data, index, report, refs)
        with self.assertRaisesRegex(ValueError, "Repeated"):
            await test_reuse(data, index, discover(data, index), refs, trials=2)
        refs["reference_attested"] = False
        with self.assertRaisesRegex(ValueError, "independent"):
            await test_reuse(data, index, discover(data, index), refs)


if __name__ == "__main__":
    unittest.main()
