import unittest

from alpha.evaluator_probes import evaluate_probes
from alpha.meta_methods import validation_plan


def check(key, kind, **extra):
    return {"id": key, "label": key, "kind": kind, **extra}


def plan(*checks):
    return {"title": "Example", "checks": list(checks)}


class MetaMethodsTests(unittest.TestCase):
    def test_independent_of_evaluator_implementation(self):
        result = validation_plan(plan(
            check("amount", "equals", field="output.amount", value=10),
            check("financial", "llm", rubric="Compare to the independently calculated expected value."),
            check("design", "human", rubric="Assess visual appeal and originality."),
            check("mixed", "llm", rubric="Check the documented contract and human preference."),
            check("ambiguous", "llm", rubric="Is the output good?"),
            check("uncertainty", "decision", field="output.decision"),
        ))
        rows = {r["id"]: r for r in result["checks"]}
        self.assertEqual(rows["amount"]["basis"], "objective")
        self.assertEqual(rows["financial"]["basis"], "objective")
        self.assertEqual(rows["financial"]["mutation_runner"], "not_supported_for_this_check")
        self.assertEqual(rows["design"]["basis"], "subjective")
        self.assertEqual(rows["mixed"]["basis"], "mixed")
        self.assertEqual(rows["ambiguous"]["basis"], "unknown")
        self.assertEqual(rows["uncertainty"]["methods"][0]["id"], "diagnostic_calibration")
        self.assertTrue(all(r["status"] == "unvalidated" for r in rows.values()))
        self.assertEqual(result["practical_contribution"]["status"], "unmeasured")

    def test_operator_reference_is_not_validation(self):
        source = plan(check("quality", "llm", rubric="Check quality."))
        result = validation_plan(source, {"quality": {"basis": "objective",
                                                      "reference": "Independent calculation"}})
        self.assertEqual(result["checks"][0]["basis_source"], "operator")
        self.assertEqual(result["checks"][0]["status"], "unvalidated")
        with self.assertRaises(ValueError):
            validation_plan(source, {"other": {"basis": "objective", "reference": "oracle"}})

    def test_fault_and_harmless_variation_have_distinct_labels(self):
        source = plan(check("amount", "equals", field="output.amount", value=10),
                      check("style", "llm", rubric="Assess style preference."))
        fixtures = [{"id": "one", "observation": {"output": {"amount": 10, "wording": "total"}},
                     "faults": [{"field": "output.amount", "value": 9}],
                     "variations": [{"field": "output.wording", "value": "sum"}]}]
        result = evaluate_probes(source, fixtures)
        self.assertEqual(result["faults"], 1)
        self.assertEqual(result["variations"], 1)
        self.assertEqual(result["by_probe_kind"]["variation"]["clear"], 1)
        self.assertEqual(result["excluded_check_ids"], ["style"])
        self.assertEqual(result["recall"], 1)
        self.assertEqual(result["false_alarm_rate"], 0)

    def test_overly_strict_check_rejects_acceptable_variation(self):
        source = plan(check("wording", "equals", field="output.wording", value="total"))
        fixtures = [{"id": "one", "observation": {"output": {"wording": "total"}},
                     "faults": [{"field": "output.wording", "value": "profit"}],
                     "variations": [{"field": "output.wording", "value": "sum"}]}]
        result = evaluate_probes(source, fixtures)
        self.assertEqual(result["by_probe_kind"]["variation"]["flag"], 1)
        self.assertEqual(result["false_alarm_rate"], .5)

    def test_conflicting_labels_and_nonobjective_only_are_rejected(self):
        source = plan(check("amount", "equals", field="output.amount", value=10))
        mutation = {"field": "output.amount", "value": 9}
        fixtures = [{"id": "one", "observation": {"output": {"amount": 10}},
                     "faults": [mutation], "variations": [mutation]}]
        with self.assertRaises(ValueError):
            evaluate_probes(source, fixtures)
        with self.assertRaises(ValueError):
            evaluate_probes(plan(check("quality", "human", rubric="Assess visual appeal.")), fixtures)
        with self.assertRaises(ValueError):
            evaluate_probes(plan(check("decision", "decision", field="output.amount")), fixtures)


if __name__ == "__main__":
    unittest.main()
