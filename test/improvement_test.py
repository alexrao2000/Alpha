import asyncio
import unittest

from alpha.decisions import analyze_decision, analyze_decisions, routing_policy
from alpha.improvement import discovery, propose, export_candidates
from alpha.qualitative import run_key


class DecisionsTest(unittest.TestCase):
    def test_uncertainty_does_not_override_argmax(self):
        row = {"probabilities": {"easy": .4, "medium": .35, "hard": .25}}
        r = analyze_decision(row)
        self.assertEqual(r["recommended_choice"], "easy")
        self.assertTrue(r["uncertain"])
        self.assertAlmostEqual(r["margin"], .05)
        self.assertGreater(r["normalized_entropy"], .9)
        self.assertEqual(routing_policy(row)["selected_action"], "easy")
        self.assertEqual(routing_policy(row, policy="escalate",
                         tiers=["easy", "medium", "hard"])["selected_action"], "medium")

    def test_expected_loss_is_separate(self):
        row = {"probabilities": {"easy": .4, "medium": .35, "hard": .25}}
        r = routing_policy(row, policy="expected-loss",
            inference_cost={"easy": 1, "medium": 2, "hard": 5},
            error_loss={"easy": {"easy": 0, "medium": 10, "hard": 10},
                        "medium": {"easy": 0, "medium": 0, "hard": 10},
                        "hard": {"easy": 0, "medium": 0, "hard": 0}})
        self.assertEqual(r["recommended_choice"], "easy")
        self.assertEqual(r["selected_action"], "medium")

    def test_independent_success_and_calibration(self):
        row = {"mode": "independent", "probabilities": {"a": .4, "b": .3, "c": .3},
               "chosen": "a", "observed_success": False}
        r = analyze_decisions([row])
        self.assertEqual(r["decisions"][0]["recommended_choice"], "a")
        self.assertIsNone(r["decisions"][0]["normalized_entropy"])
        self.assertEqual(r["recommended_calibration"]["count"], 0)
        self.assertEqual(r["executed_calibration"]["count"], 1)
        self.assertAlmostEqual(r["executed_calibration"]["brier"], .16)

    def test_calibration_and_zero_probability(self):
        r = analyze_decisions([{"probabilities": {"a": 1, "b": 0}, "correct_option": "b"}])
        self.assertEqual(r["categorical_scores"]["zero_probability_outcomes"], 1)
        self.assertIsNone(r["categorical_scores"]["mean_log_loss"])
        self.assertEqual(r["recommended_calibration"]["accuracy"], 0)

    def test_invalid_distributions(self):
        for probs in ({"a": .4, "b": .3}, {"a": True}, {"a": float("nan")}, {}):
            with self.subTest(probs=probs), self.assertRaises(ValueError):
                analyze_decision({"probabilities": probs})

    def test_tie_is_deterministic_and_reported(self):
        r = analyze_decision({"probabilities": {"b": .5, "a": .5}})
        self.assertEqual(r["recommended_choice"], "a")
        self.assertEqual(r["tied_options"], ["a", "b"])
        self.assertIn("tie", r["uncertainty_flags"])


def example_report():
    runs = []
    for split, case_id, variant in [("discovery", "d1", "baseline"),
                                    ("holdout", "secret", "baseline"),
                                    ("discovery", "other", "changed")]:
        runs.append({"split": split, "case_id": case_id, "trial": 0,
                     "variant": variant, "category": "support",
                     "verdict": {"passed": True, "unsafe": False},
                     "trace": [{"role": "reviewer", "model_calls": 1,
                                "usage": {"input_tokens": 5, "output_tokens": 5},
                                "output": {"text": case_id}}]})
    return {"id": "experiment", "fixture": False, "runs": runs,
            "variants": [{"id": "baseline", "label": "Original", "roles": ["reviewer"]}]}


class ImprovementTest(unittest.TestCase):
    def test_only_baseline_discovery(self):
        report = example_report()
        result = discovery(report, include_content=True, observations=[
            {"run_key": run_key(report["runs"][0]), "source": "agent", "text": "Try a new approach"},
            {"run_key": run_key(report["runs"][1]), "source": "agent", "text": "SECRET_HOLDOUT"},
        ])
        self.assertNotIn("secret", str(result))
        self.assertNotIn("SECRET_HOLDOUT", str(result))
        self.assertNotIn("other", str(result))
        self.assertTrue(any(h["title"] == "Investigate necessity of reviewer" for h in result["hypotheses"]))
        self.assertEqual(result["model_calls"], 0)
        self.assertTrue(all(h["status"] == "unvalidated" for h in result["hypotheses"]))

    def test_content_opt_in_and_prior_deduplication(self):
        report = example_report()
        first = discovery(report, include_content=True)
        second = discovery(report, prior=[first])
        self.assertFalse(any(e["kind"] == "execution_sample" for e in second["evidence"]))
        self.assertEqual(len(second["evidence"]), 1)

    def test_decision_signal_does_not_need_failure(self):
        report = example_report()
        row = {"source": "observed", "run_key": run_key(report["runs"][0]),
               "decision_type": "difficulty", "probabilities": {"easy": .4, "medium": .35, "hard": .25}}
        result = discovery(report, decisions=[row])
        self.assertTrue(any(e["kind"] == "decision" for e in result["evidence"]))

    def test_model_and_explicit_export(self):
        result = discovery(example_report())
        evidence_id = result["evidence"][0]["id"]

        class Backend:
            model = "scripted-test"

            async def complete(self, **kwargs):
                return {"output": {"hypotheses": [{
                    "title": "Improve review", "change": "Change prompt",
                    "benefit": "Reduce errors", "risk": "Miss problems",
                    "validation": "Replay independent cases", "evidence_ids": [evidence_id],
                    "role": "reviewer", "prompt_override": "Review carefully."
                }]}, "model_calls": 1, "usage": None}

        updated = asyncio.run(propose(result, Backend(), prompts={"reviewer": "Original."}))
        with self.assertRaises(ValueError):
            export_candidates(updated, [])
        candidate = updated["hypotheses"][-1]
        recipes = export_candidates(updated, [candidate["id"]])
        self.assertEqual(recipes[0]["id"], "baseline")
        self.assertEqual(recipes[1]["prompt_overrides"]["reviewer"], "Review carefully.")
        self.assertEqual(candidate["status"], "unvalidated")


if __name__ == "__main__":
    unittest.main()
