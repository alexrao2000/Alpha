"""Probe deterministic evaluation plans using authored synthetic successes and faults."""
from copy import deepcopy

from .meta_evaluation import assess_plan
from .methodologies import fingerprint, validate_plan
from .meta_methods import OBJECTIVE_KINDS


def assign(row, field, value):
    path = field.split(".") if isinstance(field, str) else []
    if len(path) < 2 or path[0] != "output":
        raise ValueError("Probe fields must be present under output.")
    target = row
    for key in path[:-1]:
        if not isinstance(target, dict) or key not in target:
            raise ValueError("Probe field missing from synthetic output.")
        target = target[key]
    if not isinstance(target, dict) or path[-1] not in target:
        raise ValueError("Probe field missing from synthetic output.")
    if value == target[path[-1]] and type(value) is type(target[path[-1]]):
        raise ValueError("A mutation must change the synthetic output.")
    target[path[-1]] = value


def evaluate_probes(raw_plan, fixtures):
    plan = validate_plan(raw_plan)
    excluded = [c["id"] for c in plan["checks"] if c["kind"] not in OBJECTIVE_KINDS]
    plan = {**plan, "checks": [c for c in plan["checks"] if c["kind"] in OBJECTIVE_KINDS]}
    if not plan["checks"]:
        raise ValueError("Mutation probes require at least one deterministic objective predicate. Use independent reference calibration for semantic or diagnostic checks.")
    if not isinstance(fixtures, list) or not 1 <= len(fixtures) <= 50:
        raise ValueError("Supply 1 to 50 synthetic success fixtures.")
    cases, seen, kinds = [], set(), {}
    for fixture in fixtures:
        if not isinstance(fixture, dict):
            raise ValueError("Invalid synthetic fixture.")
        key, good, faults = (fixture.get(field) for field in ("id", "observation", "faults"))
        if (not isinstance(key, str) or not key or "/" in key or key in seen or not isinstance(good, dict)
                or not isinstance(faults, list) or not 1 <= len(faults) <= 10):
            raise ValueError("Each synthetic fixture needs a unique ID, observation, and 1 to 10 faults.")
        variations = fixture.get("variations", [])
        if not isinstance(variations, list) or len(variations) > 10:
            raise ValueError("Supply zero to ten independently justified harmless variations per fixture.")
        seen.add(key)
        row = {**good, "id": key}
        cases.append({"row": row, "groups": [key], "problem": False})
        kinds[key] = "original"
        mutations = set()
        for name, items, problem in (("fault", faults, True), ("variation", variations, False)):
            for index, mutation in enumerate(items, 1):
                if not isinstance(mutation, dict) or set(mutation) != {"field", "value"}:
                    raise ValueError("Each mutation needs a field and replacement value.")
                changed = deepcopy(row)
                changed["id"] = f"{key}/{name}-{index}"
                assign(changed, mutation["field"], mutation["value"])
                identity = fingerprint(changed["output"])
                if identity in mutations:
                    raise ValueError("Duplicate or conflicting mutations within a fixture.")
                mutations.add(identity)
                kinds[changed["id"]] = name
                cases.append({"row": changed, "groups": [key], "problem": problem})
    result = assess_plan(plan, cases)
    breakdown = {}
    for record in result["records"]:
        kind = kinds[record["observation_id"]]
        record["probe_kind"] = kind
        counts = breakdown.setdefault(kind, {"flag": 0, "clear": 0, "abstain": 0})
        counts[record["prediction"]] += 1
    return {"evidence": "synthetic evaluator probes",
            "fixtures": len(fixtures),
            "faults": sum(c["problem"] for c in cases),
            "variations": sum(kind == "variation" for kind in kinds.values()),
            "by_probe_kind": breakdown,
            "excluded_check_ids": excluded,
            "note": "Operator-supplied labels are assumed, not independently verified by Alpha. Synthetic results do not establish natural-failure coverage.",
            **result}
