import asyncio
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from alpha.eval_generator_benchmark import benchmark, prepare


def fixture():
    discovery = {"rows": [
        {"id": "d1", "name": "answer", "type": "GENERATION", "input": "2+2", "output": {"value": 4}},
        {"id": "d2", "name": "answer", "type": "GENERATION", "input": "2+3", "output": {"value": 5}},
        {"id": "d3", "name": "answer", "type": "GENERATION", "input": "2+4", "output": {"value": 6}},
    ]}
    evaluation = {"rows": [
        {"id": "e1", "name": "answer", "type": "GENERATION", "input": "3+4", "output": {"value": 7}},
        {"id": "e2", "name": "answer", "type": "GENERATION", "input": "3+4", "output": {"value": "wrong"}},
    ]}
    manifest = {"version": 1, "projects": [{
        "id": "calculator", "family": "calculator", "partition": "development",
        "industry": "education", "task_difficulty": "simple", "evaluation_difficulty": "simple",
        "discovery": discovery, "evaluation": evaluation,
    }]}
    references = {"reference_attested": True, "projects": {"calculator": [
        {"observation_id": "e1", "problem": False, "unit": "same-task"},
        {"observation_id": "e2", "problem": True, "unit": "same-task",
         "failure_mode": "wrong-type", "reason": "PRIVATE_REFERENCE"},
    ]}}
    return manifest, references


class Backend:
    model = "scripted-test-double"

    def __init__(self):
        self.prompts = []

    async def complete(self, *, schema, prompt):
        self.prompts.append(prompt)
        row = json.loads(prompt.split("\nObservation:\n", 1)[1])
        output = {"verdict": "fail" if row["output"]["value"] == "wrong" else "pass",
                  "reason": "Scripted"}
        return {"output": output, "usage": {"input_tokens": 1, "output_tokens": 1}}


class BenchmarkTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_free_suite_reuses_actual_alpha_runner(self):
        manifest, refs = fixture()
        with TemporaryDirectory() as temp:
            out = Path(temp) / "result"
            report = await benchmark(manifest, refs, out=out)
            result = report["projects"][0]["results"]["alpha-local"]
            self.assertEqual(result["grade"]["recall"], 1)
            self.assertEqual(result["grade"]["false_alarm_rate"], 0)
            self.assertEqual(result["grade"]["coverage"], 1)
            self.assertEqual(report["summary"]["alpha-local"]["model_calls"], 0)
            self.assertEqual(report["strata"]["industry"]["education"]["alpha-local"]["projects"], 1)
            self.assertEqual(json.loads((out / "report.json").read_text()), report)

    async def test_nested_shape_requires_three_discovery_examples(self):
        manifest, refs = fixture()
        manifest["projects"][0]["discovery"]["rows"].pop()
        report = await benchmark(manifest, refs)
        result = report["projects"][0]["results"]["alpha-local"]
        self.assertFalse(any(c["field"] == "output.value"
                             for p in result["plans"] for c in p["checks"]))
        self.assertEqual(result["grade"]["recall"], 0)
        self.assertEqual(result["grade"]["false_alarm_rate"], 0)

    async def test_bundled_smoke_fixture_distinguishes_shape_from_arithmetic(self):
        root = Path(__file__).resolve().parents[1] / "examples" / "eval-generator-benchmark"
        manifest = json.loads((root / "manifest.json").read_text())
        refs = json.loads((root / "references.json").read_text())
        report = await benchmark(manifest, refs)
        result = report["projects"][0]["results"]["alpha-local"]
        self.assertEqual(result["grade"]["recall"], .5)
        self.assertEqual(result["grade"]["false_alarm_rate"], 0)
        self.assertEqual(result["grade"]["failure_modes"]["type"]["recall"], 1)
        self.assertEqual(result["grade"]["failure_modes"]["arithmetic"]["recall"], 0)

    async def test_generator_only_receives_discovery_and_suite_is_reused(self):
        manifest, refs = fixture()
        seen = []
        async def custom(arm, discovery, backend):
            seen.append(deepcopy(discovery))
            return [{"title": "Type", "checks": [{"id": "type", "kind": "type",
                     "label": "Numeric", "field": "output.value", "value": "number"}]}]
        report = await benchmark(manifest, refs, generator=custom)
        self.assertEqual(len(seen), 1)
        self.assertEqual({r["id"] for r in seen[0]["rows"]}, {"d1", "d2", "d3"})
        self.assertNotIn("PRIVATE_REFERENCE", json.dumps(seen))
        self.assertEqual(report["projects"][0]["results"]["alpha-local"]["grade"]["recall"], 1)

    async def test_budget_is_preflighted_for_whole_suite(self):
        manifest, refs = fixture()
        async def custom(arm, discovery, backend):
            return [{"title": "Judge", "checks": [{"id": "judge", "kind": "llm",
                     "label": "Correctness", "rubric": "Check accuracy."}]}]
        backend = Backend()
        result = await benchmark(manifest, refs, generator=custom, backend=backend,
                                 arms=["raw-llm"], max_calls=1)
        arm = result["projects"][0]["results"]["raw-llm"]
        self.assertEqual(arm["status"], "incomplete")
        self.assertEqual(arm["grade"]["coverage"], 0)
        self.assertEqual(backend.prompts, [])
        with TemporaryDirectory() as temp:
            out = Path(temp) / "result"
            result = await benchmark(manifest, refs, generator=custom, backend=backend,
                                     arms=["raw-llm"], max_calls=2, out=out)
            self.assertEqual(result["summary"]["raw-llm"]["model_calls"], 2)
            self.assertEqual(result["summary"]["raw-llm"]["macro_balanced_accuracy_all"], 1)
            ledger = json.loads((out / "calculator--raw-llm--ledger.json").read_text())
            self.assertEqual(len(ledger["attempts"]), 2)
            self.assertTrue(all(a["role"] == "evaluation" for a in ledger["attempts"]))
            self.assertNotIn("PRIVATE_REFERENCE", json.dumps(backend.prompts))

    async def test_absent_scopes_abstain_instead_of_passing(self):
        manifest, refs = fixture()
        async def custom(arm, discovery, backend):
            return [{"title": "Wrong scope", "scope": {"name": "other"}, "checks": [
                {"id": "numeric", "kind": "type", "label": "Numeric",
                 "field": "output.value", "value": "number"}]}]
        report = await benchmark(manifest, refs, generator=custom)
        grade = report["projects"][0]["results"]["alpha-local"]["grade"]
        self.assertEqual(grade["coverage"], 0)
        self.assertEqual(grade["balanced_accuracy"], 0)

    def test_project_families_and_duplicate_evidence_cannot_cross_splits(self):
        manifest, refs = fixture()
        other = deepcopy(manifest["projects"][0])
        other.update(id="calculator-new", partition="holdout")
        manifest["projects"].append(other)
        refs["projects"]["calculator-new"] = deepcopy(refs["projects"]["calculator"])
        with self.assertRaisesRegex(ValueError, "families"):
            prepare(manifest, refs)
        manifest, refs = fixture()
        manifest["projects"][0]["evaluation"]["rows"][0].update(input="2+2", output={"value": 4})
        with self.assertRaisesRegex(ValueError, "Identical"):
            prepare(manifest, refs)


if __name__ == "__main__":
    unittest.main()
