"""Choose evidence for validating evaluators, not for grading applications.

A deterministic check is an objective predicate, not proof that its predicate
expresses the right requirement. A language-model judge may assess an
objective requirement. Keep practical contribution separate from accuracy.
"""
from __future__ import annotations

import re

from .methodologies import fingerprint, validate_plan


OBJECTIVE_KINDS = frozenset(("required", "equals", "not_equals", "contains", "max", "min", "type"))
BASES = ("objective", "subjective", "mixed", "unknown")
# These clues are intentionally conservative. They classify proposed criteria,
# not reference labels, and cannot establish the intended business behavior.
OBJECTIVE_CLUE = re.compile(
    r"\b(?:ground truth|reference answer|expected (?:value|result|output|state)|"
    r"independent(?:ly)? (?:calculate\w*|verify\w*|verified|reference)|"
    r"schema|exact match|documented (?:contract|requirement)|"
    r"database state|executable tests?|verified facts?)\b", re.I)
SUBJECTIVE_CLUE = re.compile(
    r"\b(?:human preference|user preference|aesthetic\w*|visual appeal|"
    r"originality|style preference|perceived quality|tone|"
    r"helpfulness|clarity|elegance|design quality|taste|likability)\b", re.I)

METHODS = {
    "objective": [
        {"id": "independent_oracle", "evidence": "Known answers, explicit requirements, independently computed values or verified state.",
         "measure": "Agreement with independently established correct and incorrect outcomes."},
        {"id": "mutation_probes", "evidence": "Independently verified faults AND harmless variations of accepted cases.",
         "measure": "Fault detection, false alarms and abstention; report synthetic results separately from natural failures."},
    ],
    "subjective": [
        {"id": "preference_calibration", "evidence": "Independent human ratings or blind A/B preferences on representative outputs.",
         "measure": "Agreement, discrimination and coverage on fresh tasks; ties and disagreement are retained."},
        {"id": "consistency", "evidence": "Equivalent outputs, reversed A/B order and repeated independent reviews.",
         "measure": "Invariance where appropriate, order bias and stability; consistency alone is not accuracy."},
    ],
    "unknown": [
        {"id": "reference_discovery", "evidence": "Identify what makes the outcome correct or preferable using requirements, verified results or human feedback.",
         "measure": "Unvalidated until an independent reference can be established."},
    ],
}


def infer_basis(check):
    kind = check["kind"]
    if kind == "decision":
        return "unknown", "Decision uncertainty is a diagnostic signal, not a correctness verdict."
    if kind in OBJECTIVE_KINDS:
        return "objective", "The configured predicate is deterministic; its intended threshold or expected value still needs independent justification."
    text = check["label"] + "\n" + check.get("rubric", "")
    objective, subjective = OBJECTIVE_CLUE.search(text), SUBJECTIVE_CLUE.search(text)
    if objective and subjective:
        return "mixed", "The rubric contains both reference-based and preference-based criteria. Validate them separately."
    if objective:
        return "objective", "The rubric mentions a concrete reference or contract; confirm that the independent reference exists."
    if subjective:
        return "subjective", "The rubric contains preference or qualitative criteria; obtain independent human judgments."
    return "unknown", "The judge type alone does not establish whether its criterion is objective or subjective."


def validate_references(references, ids):
    if references is None:
        return {}
    if not isinstance(references, dict) or set(references) - ids:
        raise ValueError("Reference overrides must be keyed by existing check IDs.")
    for record in references.values():
        if (not isinstance(record, dict) or set(record) != {"basis", "reference"}
                or record["basis"] not in BASES
                or not isinstance(record["reference"], str)
                or not 1 <= len(record["reference"].strip()) <= 2000):
            raise ValueError("Each override needs a valid basis and independent reference description.")
    return references


def validation_plan(raw_plan, references=None):
    """Recommend validation methods per check, keeping all claims provisional."""
    plan = validate_plan(raw_plan)
    references = validate_references(references, {c["id"] for c in plan["checks"]})
    checks = []
    for check in plan["checks"]:
        basis, reason = infer_basis(check)
        override = references.get(check["id"])
        if override:
            basis, reason = override["basis"], "Operator-described reference; its validity has not been verified."
        diagnostic = check["kind"] == "decision"
        if diagnostic:
            methods = [{"id": "diagnostic_calibration",
                        "evidence": "Independent correct decisions or measured downstream outcomes.",
                        "measure": "Predictive value of uncertainty, calibration and useful escalation; not task correctness by itself."}]
        elif basis == "mixed":
            methods = [*METHODS["objective"], *METHODS["subjective"]]
        else:
            methods = METHODS[basis]
        checks.append({
            "id": check["id"], "label": check["label"], "kind": check["kind"],
            "basis": basis, "basis_source": "operator" if override else "inferred",
            "reason": reason, "reference": override["reference"] if override else None,
            "status": "unvalidated", "methods": [dict(m) for m in methods],
            "mutation_runner": ("available_with_verified_fixtures"
                                if check["kind"] in OBJECTIVE_KINDS and basis == "objective"
                                else "not_supported_for_this_check"),
        })
    return {
        "version": 1, "methodology_sha256": fingerprint(plan), "checks": checks,
        "practical_contribution": {
            "status": "unmeasured",
            "applicability": "When evaluator feedback, gating or an associated harness step changes execution.",
            "method": "Compare matched workflows with and without that component; include self-review or an alternative evaluator when useful.",
            "controls": ["Freeze candidates before independent holdout evaluation.",
                         "Use fresh state and matched tasks, models and comparable budgets.",
                         "Hold other components fixed to isolate the component under test.",
                         "Grade final outcomes independently of the evaluator being tested."],
            "metrics": ["quality", "safety", "cost", "latency", "uncertainty"],
            "runner": "alpha replay-change or alpha experiment",
            "note": "A native-model versus full-harness comparison measures the harness as a whole, not evaluator accuracy or the isolated value of one evaluator.",
        },
        "limitations": [
            "Inferred types and operator descriptions are hypotheses, not verified references.",
            "Mutation testing requires independently justified invalid and valid examples; arbitrary edits do not establish faults.",
            "Synthetic detection does not establish generalization to natural model failures.",
            "Predictive validity and practical contribution are separate measurements.",
        ],
    }
