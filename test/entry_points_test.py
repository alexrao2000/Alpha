from copy import deepcopy
import json
from pathlib import Path
import runpy
import shutil
from tempfile import TemporaryDirectory
import unittest

from alpha.adapters import load_manifest

from alpha.cross_workflow import annotation_key
from alpha.entry_points import (STRATEGIES, discover_entries, prepare_cases,
                                prospective_manifest, run_plan, validate_targets)


def stage(key, parents, request, *, contract=None, read_only=True, must_run=False):
    return {"id": key, "parents": parents, "request": request, "dependency_key": "snapshot",
            "contract_key": contract or key, "read_only": read_only, "must_run": must_run}


def target(key="target", *, partition="holdout", stages=None, scope="org"):
    return {"id": key, "flow": "forecast", "partition": partition, "scope_key": scope,
            "started_ms": 100, "input": {"amounts": [2, 3]},
            "stages": stages or [stage("fetch", [], "fetch"),
                                 stage("aggregate", ["fetch"], "sum net amounts"),
                                 stage("forecast", ["aggregate"], "forecast")]}


def source(key="source", **overrides):
    return {"id": key, "flow": "reporting", "run_id": "producer-" + key,
            "partition": "holdout", "scope_key": "org", "dependency_key": "snapshot",
            "contract_key": "aggregate", "started_ms": 10, "finished_ms": 20,
            "valid_until_ms": 110, "read_only": True, "request": "sum amounts", "output": 5,
            **overrides}


def fixture(targets=None, sources=None):
    history = {"version": 1, "turns": sources if sources is not None else [source()]}
    prospective = {"version": 1, "targets": targets if targets is not None else [target()]}
    index = {"version": 1, "annotator": "authored", "entries": {}}
    for turn in prospective_manifest(history, prospective)["turns"]:
        if turn["contract_key"] == "aggregate":
            index["entries"][annotation_key(turn)] = {"operation": "aggregate", "tags": ["amounts"]}
    refs = {"reference_attested": True, "cases": [
        {"target_id": t["id"], "unit": t["id"], "expected": {"forecast": 10}}
        for t in prospective["targets"]]}
    return history, prospective, index, refs


def execute(stage, parents, initial):
    key = stage["id"]
    if key == "fetch":
        return initial["amounts"]
    if key == "aggregate":
        return sum(parents["fetch"])
    if key == "forecast":
        return parents["aggregate"] * 2
    raise AssertionError("unexpected stage")


class EntryPointsTest(unittest.TestCase):
    def test_semantic_entry_eliminates_prefix_vs_ordinary_step_reuse(self):
        history, targets, index, refs = fixture()
        report = discover_entries(history, targets, index)
        plans = report["targets"][0]["plans"]
        self.assertEqual(plans["baseline"]["execute"], ["fetch", "aggregate", "forecast"])
        self.assertEqual(plans["exact-entry"]["execute"], plans["baseline"]["execute"])
        self.assertEqual(plans["semantic-step"]["execute"], ["fetch", "forecast"])
        self.assertEqual(plans["semantic-entry"]["execute"], ["forecast"])
        self.assertEqual(plans["semantic-entry"]["skip"], ["fetch"])
        self.assertEqual(plans["semantic-entry"]["inject"]["aggregate"]["source_id"], "source")
        cases = prepare_cases(history, targets, index, report, refs)
        self.assertNotIn("expected", cases[0]["input"])
        for arm in STRATEGIES:
            observed = []
            def runner(s, parents, initial):
                observed.append(s["id"])
                return execute(s, parents, initial)
            result = run_plan(cases[0]["input"], arm, runner)
            self.assertEqual(result["final_outputs"], refs["cases"][0]["expected"])
            self.assertEqual(observed, plans[arm]["execute"])

    def test_bad_semantic_match_changes_final_outcome(self):
        history, targets, index, refs = fixture(sources=[source(output=7)])
        report = discover_entries(history, targets, index)
        case = prepare_cases(history, targets, index, report, refs)[0]
        self.assertEqual(run_plan(case["input"], "baseline", execute)["final_outputs"], case["expected"])
        self.assertNotEqual(run_plan(case["input"], "semantic-entry", execute)["final_outputs"], case["expected"])

    def test_shared_predecessor_and_mandatory_stage_not_skipped(self):
        graph = [stage("fetch", [], "fetch", must_run=True),
                 stage("intermediate", ["fetch"], "intermediate"),
                 stage("aggregate", ["intermediate"], "sum net amounts"),
                 stage("audit", ["intermediate"], "audit", read_only=False),
                 stage("forecast", ["aggregate", "audit"], "forecast")]
        history, targets, index, _ = fixture(targets=[target(stages=graph)])
        plan = discover_entries(history, targets, index)["targets"][0]["plans"]["semantic-entry"]
        self.assertEqual(plan["execute"], ["fetch", "intermediate", "audit", "forecast"])
        self.assertEqual(plan["skip"], [])
        self.assertIn("aggregate", plan["inject"])
        graph = [stage("fetch", [], "fetch", must_run=True),
                 stage("aggregate", ["fetch"], "sum net amounts"),
                 stage("forecast", ["aggregate"], "forecast")]
        history, targets, index, _ = fixture(targets=[target(stages=graph)])
        plan = discover_entries(history, targets, index)["targets"][0]["plans"]["semantic-entry"]
        self.assertEqual(plan["execute"], ["fetch", "forecast"])
        self.assertEqual(plan["skip"], [])

    def test_rejects_stale_future_wrong_scope_contract_partition_and_effects(self):
        for overrides in ({"scope_key": "other"}, {"dependency_key": "different"},
                          {"contract_key": "wrong"}, {"partition": "discovery"},
                          {"flow": "forecast"}, {"read_only": False}, {"output": None},
                          {"valid_until_ms": 99}, {"finished_ms": 100}):
            with self.subTest(overrides=overrides):
                history, targets, index, _ = fixture(sources=[source(**overrides)])
                plan = discover_entries(history, targets, index)["targets"][0]["plans"]["semantic-entry"]
                self.assertEqual(plan["inject"], {})
                self.assertEqual(plan["skip"], [])
        history, targets, index, _ = fixture(targets=[target(stages=[
            stage("fetch", [], "fetch"), stage("aggregate", ["fetch"], "sum net amounts", read_only=False),
            stage("forecast", ["aggregate"], "forecast")])])
        plan = discover_entries(history, targets, index)["targets"][0]["plans"]["semantic-entry"]
        self.assertEqual(plan["inject"], {})
        self.assertEqual(plan["execute"], ["fetch", "aggregate", "forecast"])

    def test_exact_checkpoint_and_shared_producer_grouping(self):
        history, targets, index, refs = fixture(
            targets=[target("one"), target("two")], sources=[source(request="sum net amounts")])
        report = discover_entries(history, targets, index)
        self.assertEqual(report["targets"][0]["plans"]["exact-entry"]["skip"], ["fetch"])
        cases = prepare_cases(history, targets, index, report, refs)
        self.assertEqual(cases[0]["evaluation_unit"], cases[1]["evaluation_unit"])

    def test_frozen_plan_validation_and_no_target_history(self):
        history, targets, index, refs = fixture()
        report = discover_entries(history, targets, index)
        modified = deepcopy(report)
        modified["targets"][0]["plans"]["semantic-entry"]["skip"] = []
        with self.assertRaisesRegex(ValueError, "Frozen"):
            prepare_cases(history, targets, index, modified, refs)
        case = prepare_cases(history, targets, index, report, refs)[0]["input"]
        case["plans"]["semantic-entry"]["execute"] = []
        with self.assertRaisesRegex(ValueError, "Invalid entry plan"):
            run_plan(case, "semantic-entry", execute)
        history["turns"][0]["run_id"] = "target"
        with self.assertRaisesRegex(ValueError, "disjoint"):
            prospective_manifest(history, targets)
        targets["targets"][0]["stages"][0]["parents"] = ["forecast"]
        with self.assertRaisesRegex(ValueError, "earlier"):
            validate_targets(targets)


class EntryAdapterTest(unittest.IsolatedAsyncioTestCase):
    async def test_example_replays_real_stages_and_grades_final_outcome(self):
        example = Path(__file__).resolve().parents[1] / "examples" / "workflow-entry"
        history, targets, index, refs = runpy.run_path(str(example / "prepare.py"))["fixture"]()
        frozen = discover_entries(history, targets, index)
        cases = prepare_cases(history, targets, index, frozen, refs)
        with TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for name in ("adapter.json", "worker.py", "grader.py"):
                shutil.copyfile(example / name, directory / name)
            (directory / "cases.json").write_text(json.dumps(cases), encoding="utf-8")
            adapter = load_manifest(directory / "adapter.json")
            by_id = {c["id"]: c for c in adapter.cases}
            for variant in adapter.variants:
                for case_id in ("held-good", "held-bad"):
                    with self.subTest(variant=variant["id"], case=case_id):
                        result = await adapter.run_task(test_case=by_id[case_id], variant=variant,
                                                        backend=None, trial=1)
                        self.assertIsNone(result["error"])
                        semantic = variant["id"].startswith("semantic-")
                        self.assertEqual(result["verdict"]["passed"], not (semantic and case_id == "held-bad"))
                        if variant["id"] == "semantic-entry":
                            self.assertEqual(result["final_state"]["executed"], ["forecast"])
                            self.assertEqual(result["final_state"]["skipped"], ["retrieve"])
                        elif variant["id"] == "semantic-step":
                            self.assertEqual(result["final_state"]["executed"], ["retrieve", "forecast"])


if __name__ == "__main__":
    unittest.main()
