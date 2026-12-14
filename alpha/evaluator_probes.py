"""Probe deterministic evaluation plans using authored synthetic successes and faults."""
from copy import deepcopy

from .meta_evaluation import assess_plan
from .methodologies import validate_plan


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
        raise ValueError("A fault must change the synthetic output.")
    target[path[-1]] = value


def evaluate_probes(raw_plan, fixtures):
    plan = validate_plan(raw_plan)
    if not isinstance(fixtures, list) or not 1 <= len(fixtures) <= 50:
        raise ValueError("Supply 1 to 50 synthetic success fixtures.")
    cases, seen = [], set()
    for fixture in fixtures:
        if not isinstance(fixture, dict):
            raise ValueError("Invalid synthetic fixture.")
        key, good, faults = (fixture.get(field) for field in ("id", "observation", "faults"))
        if (not isinstance(key, str) or not key or "/" in key or key in seen or not isinstance(good, dict)
                or not isinstance(faults, list) or not 1 <= len(faults) <= 10):
            raise ValueError("Each synthetic fixture needs a unique ID, observation, and 1 to 10 faults.")
        seen.add(key)
        row = {**good, "id": key}
        cases.append({"row": row, "groups": [key], "problem": False})
        for index, fault in enumerate(faults, 1):
            if not isinstance(fault, dict) or set(fault) != {"field", "value"}:
                raise ValueError("Each synthetic fault needs a field and replacement value.")
            bad = deepcopy(row)
            bad["id"] = f"{key}/fault-{index}"
            assign(bad, fault["field"], fault["value"])
            cases.append({"row": bad, "groups": [key], "problem": True})
    result = assess_plan(plan, cases)
    return {"evidence": "synthetic evaluator probes",
            "fixtures": len(fixtures), "faults": len(cases) - len(fixtures), **result}
