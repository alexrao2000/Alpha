import json
import unittest

from alpha.judge_discovery import discover, validate_candidates


PLAN = {"title": "Revenue", "checks": [
    {"id": "answer", "label": "Revenue accuracy", "kind": "llm",
     "rubric": "Baseline rubric"}
]}


def dataset():
    def split(prefix):
        rows = [
            {"id": prefix + "-good", "input": prefix + " question", "output": "correct"},
            {"id": prefix + "-bad", "input": prefix + " question", "output": "incorrect"},
        ]
        return {"snapshot": {"rows": rows}, "labels": [
            {"observation_id": rows[0]["id"], "problem": False, "unit": prefix + "-g"},
            {"observation_id": rows[1]["id"], "problem": True, "unit": prefix + "-b",
             "reason": prefix + " independent reference"},
        ]}
    return {"reference_attested": True, "discovery": split("discovery"),
            "holdout": split("PRIVATE_HOLDOUT")}


class Backend:
    model = "scripted-test-double"

    def __init__(self, improve=True):
        self.prompts = []
        self.improve = improve

    async def complete(self, *, schema, prompt):
        self.prompts.append(prompt)
        if "candidates" in schema["properties"]:
            output = {"candidates": [
                {"rubric": "Compare verified values", "hypothesis": "Ground the decision"},
                {"rubric": "Check each metric separately", "hypothesis": "Avoid omission"},
            ]}
        else:
            row = json.loads(prompt.split("\nObservation:\n", 1)[1])
            rubric = prompt.split("\nRubric:\n", 1)[1].split("\nObservation:\n", 1)[0]
            status = "pass"
            if self.improve and rubric == "Compare verified values" and row["output"] == "incorrect":
                status = "fail"
            output = {"verdict": status, "reason": "Scripted verdict"}
        return {"output": output, "usage": {"input_tokens": 1, "output_tokens": 1}}


class JudgeDiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_selection_freezes_before_holdout(self):
        backend = Backend()
        report = await discover(PLAN, "answer", dataset(), backend, candidates=2, max_calls=11)
        self.assertEqual(report["model_attempts"], 11)
        self.assertEqual(report["discovery_baseline"]["balanced_accuracy"], .5)
        self.assertEqual(report["holdout"]["candidate"]["balanced_accuracy"], 1)
        self.assertEqual(report["proposed_plan"]["checks"][0]["rubric"], "Compare verified values")
        self.assertEqual(report["selected_sha256"], report["candidates"][0]["sha256"])
        self.assertEqual(report["status"], "exploratory")
        self.assertTrue(all("PRIVATE_HOLDOUT" not in p for p in backend.prompts[:7]))
        self.assertTrue(all("independent reference" not in p for p in backend.prompts[7:]))
        self.assertIn("discovery independent reference", backend.prompts[2])
        self.assertEqual(PLAN["checks"][0]["rubric"], "Baseline rubric")

    async def test_no_candidate_does_not_open_holdout(self):
        backend = Backend(improve=False)
        report = await discover(PLAN, "answer", dataset(), backend, candidates=2, max_calls=11)
        self.assertEqual(report["status"], "no_candidate")
        self.assertIsNone(report["holdout"])
        self.assertIsNone(report["proposed_plan"])
        self.assertEqual(len(backend.prompts), 7)

    async def test_preflight_rejects_overlap_budget_and_unattested_labels(self):
        backend = Backend()
        data = dataset()
        data["holdout"]["labels"][0]["unit"] = "discovery-g"
        with self.assertRaisesRegex(ValueError, "overlap"):
            await discover(PLAN, "answer", data, backend, candidates=2)
        with self.assertRaisesRegex(ValueError, "budget"):
            await discover(PLAN, "answer", dataset(), backend, candidates=2, max_calls=10)
        data = dataset()
        data["reference_attested"] = False
        with self.assertRaisesRegex(ValueError, "independent"):
            await discover(PLAN, "answer", data, backend, candidates=2)
        self.assertEqual(backend.prompts, [])

    async def test_exact_evidence_overlap_with_different_ids(self):
        data = dataset()
        data["holdout"]["snapshot"]["rows"][0]["input"] = "discovery question"
        with self.assertRaisesRegex(ValueError, "Identical"):
            await discover(PLAN, "answer", data, Backend(), candidates=2)

    def test_duplicate_candidate_rejected(self):
        item = {"rubric": "Same", "hypothesis": "Test"}
        with self.assertRaisesRegex(ValueError, "duplicate"):
            validate_candidates({"candidates": [item, item]}, 2, "Baseline rubric")


if __name__ == "__main__":
    unittest.main()
