import json
import unittest

from alpha.adversarial import experiment, review_template, score_reviews, validate_cases
from alpha.rubrics import DEFAULT_RUBRIC


def cases():
    return [
        {"id": "d", "group": "first", "split": "discovery", "task": "Discovery task",
         "A": "Discovery A", "B": "Discovery B", "preferred": "B"},
        {"id": "h", "group": "second", "split": "holdout", "task": "Holdout task",
         "A": "Holdout A", "B": "PRIVATE HOLDOUT REFERENCE OUTPUT", "preferred": "A"},
    ]


class Backend:
    model = "scripted-test-double"

    def __init__(self):
        self.prompts = []

    async def complete(self, *, schema, prompt):
        self.prompts.append(prompt)
        key = schema["required"][0]
        output = {"winner": "A", "reason": "Scripted judgment"} if key == "winner" else {
            key: {"addendum": "Prefer precise scope.", "critique": "Make scope clear.",
                  "artifact": "Revised output"}[key]}
        return {"output": output, "usage": {"input_tokens": 1, "output_tokens": 1}}


class AdversarialTests(unittest.IsolatedAsyncioTestCase):
    async def test_freeze_and_blinding(self):
        backend = Backend()
        report = await experiment(cases(), DEFAULT_RUBRIC, backend, max_calls=9)
        self.assertEqual(report["model_calls"], 9)
        self.assertEqual(len(report["review_pairs"]), 3)
        self.assertEqual(report["revision_quality"], "unreviewed")
        self.assertEqual(len(report["frozen_evaluator_sha256"]), 64)
        adaptation = backend.prompts[1]
        self.assertIn("Discovery task", adaptation)
        self.assertNotIn("Holdout task", adaptation)
        self.assertNotIn("PRIVATE HOLDOUT REFERENCE OUTPUT", adaptation)
        for prompt in backend.prompts[-4:]:
            self.assertNotIn("PRIVATE HOLDOUT REFERENCE OUTPUT", prompt)
            data = json.loads(prompt.split("\nDATA\n", 1)[1])
            self.assertNotIn("preferred", data)
            self.assertEqual(data["artifact"], "Holdout A")
        for prompt in (backend.prompts[3], backend.prompts[4]):
            self.assertNotIn("preferred", json.loads(prompt.split("\nDATA\n", 1)[1]))

    async def test_budget_preflight_and_no_revision(self):
        backend = Backend()
        with self.assertRaises(ValueError):
            await experiment(cases(), DEFAULT_RUBRIC, backend, max_calls=8)
        self.assertEqual(backend.prompts, [])
        result = await experiment(cases(), DEFAULT_RUBRIC, backend, max_calls=5, revise=False)
        self.assertEqual(result["model_calls"], 5)
        self.assertEqual(result["review_pairs"], [])

    async def test_independent_reviews(self):
        result = await experiment(cases(), DEFAULT_RUBRIC, Backend())
        template = review_template(result)
        self.assertNotIn("mapping", template["pairs"][0])
        pair = next(p for p in result["review_pairs"] if set(p["mapping"].values()) == {"fixed", "original"})
        item = next(p for p in template["pairs"] if p["id"] == pair["id"])
        self.assertEqual(len(item["id"]), 64)
        item["preferred"] = "A"
        expected = pair["mapping"]["A"]
        scored = score_reviews(result, template)
        self.assertEqual(scored["reviewed"], 1)
        self.assertEqual(scored["total"], 3)
        self.assertEqual(scored["comparisons"]["fixed vs original"][expected], 1)
        template["pairs"][0]["A"] = "tampered"
        with self.assertRaises(ValueError):
            score_reviews(result, template)

    def test_related_groups_and_tasks_cannot_leak(self):
        rows = cases()
        rows[1]["group"] = rows[0]["group"]
        with self.assertRaises(ValueError):
            validate_cases(rows)
        rows = cases()
        rows[1]["task"] = " discovery   TASK "
        with self.assertRaises(ValueError):
            validate_cases(rows)

    async def test_invalid_model_choice_fails(self):
        class Invalid(Backend):
            async def complete(self, **kwargs):
                return {"output": {"winner": "C", "reason": "bad"}}
        with self.assertRaises(ValueError):
            await experiment(cases(), DEFAULT_RUBRIC, Invalid())


if __name__ == "__main__":
    unittest.main()
