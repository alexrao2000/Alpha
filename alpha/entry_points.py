"""Discover alternative execution frontiers from previously computed artifacts.

The workflow contract is trusted, known before execution, and explicitly DAG
shaped. Semantic matches are hypotheses, not proof of state equivalence.
"""
from copy import deepcopy
import json

from .cross_workflow import discover as discover_reuse, validate_turns, validate_index
from .methodologies import fingerprint

STRATEGIES = ("baseline", "exact-step", "semantic-step", "exact-entry", "semantic-entry")
TARGET_FIELDS = {"id", "flow", "partition", "scope_key", "started_ms", "input", "stages"}
STAGE_FIELDS = {"id", "parents", "request", "dependency_key", "contract_key", "read_only", "must_run"}


def identifier(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 200


def validate_targets(raw):
    if not isinstance(raw, dict) or set(raw) != {"version", "targets"} or raw["version"] != 1:
        raise ValueError("Expected version-one workflow target manifest.")
    targets = raw["targets"]
    if not isinstance(targets, list) or not 1 <= len(targets) <= 1000:
        raise ValueError("Supply 1–1000 workflow targets.")
    seen = set()
    for target in targets:
        if not isinstance(target, dict) or set(target) != TARGET_FIELDS:
            raise ValueError("Invalid target fields; use a request-time workflow contract.")
        if any(not identifier(target[k]) for k in ("id", "flow", "scope_key")) or target["id"] in seen:
            raise ValueError("Invalid or duplicate workflow target ID.")
        seen.add(target["id"])
        if target["partition"] not in ("discovery", "holdout"):
            raise ValueError("Invalid workflow partition.")
        if type(target["started_ms"]) is not int or target["started_ms"] < 0:
            raise ValueError("Invalid target start time.")
        if not isinstance(target["input"], dict):
            raise ValueError("Target input must be a request-time object.")
        stages = target["stages"]
        if not isinstance(stages, list) or not 1 <= len(stages) <= 100:
            raise ValueError("Supply 1–100 topologically ordered stages.")
        stage_ids = set()
        for stage in stages:
            if not isinstance(stage, dict) or set(stage) != STAGE_FIELDS:
                raise ValueError("Invalid stage fields.")
            if any(not identifier(stage[k]) for k in ("id", "dependency_key", "contract_key")) or stage["id"] in stage_ids:
                raise ValueError("Invalid or duplicate stage ID.")
            parents = stage["parents"]
            if (not isinstance(parents, list) or any(not identifier(p) or p not in stage_ids for p in parents)
                    or len(parents) != len(set(parents))):
                raise ValueError("Stage parents must be unique earlier stages.")
            if any(type(stage[k]) is not bool for k in ("read_only", "must_run")):
                raise ValueError("Stage safety and mandatory execution must be explicit booleans.")
            stage_ids.add(stage["id"])
        if len(json.dumps(target, allow_nan=False, ensure_ascii=False).encode()) > 500_000:
            raise ValueError("Workflow target exceeds 500 KB.")
    return deepcopy(targets)


def roots(target):
    """All terminal outputs and mandatory/side-effectful stages must execute."""
    parents = {p for stage in target["stages"] for p in stage["parents"]}
    terminals = {s["id"] for s in target["stages"] if s["id"] not in parents}
    protected = terminals | {s["id"] for s in target["stages"] if not s["read_only"] or s["must_run"]}
    return terminals, protected


def stage_turn(target, stage):
    """Build a prospective request at workflow start, never from target output."""
    _, protected = roots(target)
    timestamp = target["started_ms"]
    return {
        "id": "prospective-" + fingerprint([target["id"], stage["id"]]),
        "flow": target["flow"], "run_id": target["id"], "partition": target["partition"],
        "started_ms": timestamp, "finished_ms": timestamp, "valid_until_ms": timestamp,
        "scope_key": target["scope_key"], "dependency_key": stage["dependency_key"],
        "contract_key": stage["contract_key"], "read_only": stage["id"] not in protected,
        "request": deepcopy(stage["request"]), "output": None,
    }


def prospective_manifest(history, targets):
    """Reuse the existing annotation/cache format on known request-time stages."""
    past = validate_turns(history)
    future = validate_targets(targets)
    if {t["run_id"] for t in past} & {t["id"] for t in future}:
        raise ValueError("Target runs must be disjoint from historical producer runs.")
    combined = {"version": 1, "turns": past + [stage_turn(t, s) for t in future for s in t["stages"]]}
    validate_turns(combined)
    return combined


def plan_for(target, matches, strategy):
    if strategy not in STRATEGIES:
        raise ValueError("Unknown entry-point strategy.")
    stages = {s["id"]: s for s in target["stages"]}
    terminals, protected = roots(target)
    replacements = {}
    if strategy != "baseline":
        arm = strategy.split("-")[0]
        replacements = {key: matches[key][arm] for key in stages
                        if key not in protected and matches[key][arm] is not None}

    execute, inject = set(), {}
    if strategy.endswith("-entry"):
        # Walk backwards from every required output or mandatory effect. A
        # replacement is a new entry point, cutting only its own dependencies.
        # Shared predecessors needed by another branch remain executable.
        pending = list(protected)
        while pending:
            key = pending.pop()
            if key in execute or key in inject:
                continue
            if key in replacements:
                inject[key] = replacements[key]
            else:
                execute.add(key)
                pending.extend(stages[key]["parents"])
    else:
        # Ordinary per-step caching still visits the entire original graph.
        inject = replacements
        execute = set(stages) - set(inject)
    skipped = set(stages) - execute - set(inject)
    return {
        "execute": [key for key in stages if key in execute],
        "inject": {key: inject[key] for key in stages if key in inject},
        "skip": [key for key in stages if key in skipped],
        "terminal_outputs": [key for key in stages if key in terminals],
        "bypassed_stages": len(inject) + len(skipped),
        "additional_skips": len(skipped),
    }


def discover_entries(history, targets, index, *, threshold=.6):
    target_rows = validate_targets(targets)
    combined = prospective_manifest(history, targets)
    reuse = discover_reuse(combined, index, threshold=threshold)
    by_id = {m["target_id"]: m for m in reuse["matches"]}
    rows = []
    for target in target_rows:
        matches = {stage["id"]: by_id[stage_turn(target, stage)["id"]]
                   for stage in target["stages"]}
        plans = {arm: plan_for(target, matches, arm) for arm in STRATEGIES}
        rows.append({"target_id": target["id"], "partition": target["partition"], "plans": plans})
    return {"version": 1, "status": "hypotheses_only", "history_sha256": fingerprint(history),
            "targets_sha256": fingerprint(targets), "index_sha256": fingerprint(validate_index(index)),
            "threshold": threshold, "targets": rows,
            "limitations": [
                "Stage requests and dependencies must be known before the target starts.",
                "A contract-compatible semantic match is not proof that its value satisfies the remaining task.",
                "Only previously completed, fresh, authorized, read-only artifacts from other flows are eligible.",
                "Discovery proposes graph cuts; it does not execute or validate them."
            ]}


def reference_rows(raw, targets):
    if not isinstance(raw, dict) or set(raw) != {"reference_attested", "cases"} or raw["reference_attested"] is not True:
        raise ValueError("Provide independent, explicitly attested final-outcome references.")
    cases = raw["cases"]
    if not isinstance(cases, list) or not cases:
        raise ValueError("Provide at least one reference case.")
    seen, partitions = set(), {}
    for case in cases:
        if not isinstance(case, dict) or set(case) != {"target_id", "unit", "expected"}:
            raise ValueError("Reference cases need target_id, unit and expected final outcome.")
        key, unit = case["target_id"], case["unit"]
        if not identifier(key) or key not in targets or key in seen or not identifier(unit):
            raise ValueError("Invalid or duplicate reference target.")
        seen.add(key)
        split = targets[key]["partition"]
        if partitions.setdefault(unit, split) != split:
            raise ValueError("Related reference units must stay within one partition.")
    return cases


def group_units(cases, plans, sources):
    """Conservatively group all cases sharing producer runs across any arm."""
    parent = {}
    def find(key):
        parent.setdefault(key, key)
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key
    def union(a, b):
        x, y = find(a), find(b)
        if x != y:
            parent[max(x, y)] = min(x, y)
    for case in cases:
        key = ("target", case["target_id"])
        union(key, ("unit", case["unit"]))
        for plan in plans[case["target_id"]].values():
            for match in plan["inject"].values():
                union(key, ("producer", sources[match["source_id"]]["run_id"]))
    return {case["target_id"]: "entry-unit-" + fingerprint(find(("target", case["target_id"])))
            for case in cases}


def prepare_cases(history, targets, index, frozen, references):
    """Compile frozen entry plans into standard Alpha experiment cases.

    Only selected historical artifacts enter the worker input. References
    remain in the adapter's private expected field, never stage inputs.
    """
    if not isinstance(frozen, dict) or frozen != discover_entries(
            history, targets, index, threshold=frozen.get("threshold")):
        raise ValueError("Frozen entry-point report does not match inputs and policy.")
    sources = {t["id"]: t for t in validate_turns(history)}
    target_rows = {t["id"]: t for t in validate_targets(targets)}
    plans = {r["target_id"]: r["plans"] for r in frozen["targets"]}
    refs = reference_rows(references, target_rows)
    units = group_units(refs, plans, sources)
    result = []
    for ref in refs:
        key = ref["target_id"]
        target = target_rows[key]
        selected = {match["source_id"] for p in plans[key].values() for match in p["inject"].values()}
        artifacts = {source_id: deepcopy(sources[source_id]["output"]) for source_id in sorted(selected)}
        result.append({
            "id": key, "split": target["partition"], "category": target["flow"],
            "evaluation_unit": units[key],
            "input": {"target": deepcopy(target), "plans": deepcopy(plans[key]), "artifacts": artifacts},
            "expected": deepcopy(ref["expected"]),
        })
    return result


def run_plan(case_input, strategy, execute_stage):
    """Run a frozen frontier with a trusted callback for fresh stage execution.

    execute_stage(stage, parent_outputs, initial_input) must actually perform
    the selected stage. It receives no private references or other artifacts.
    Return a JSON-compatible stage output; record actual model/tool calls
    separately in the native adapter.
    """
    if strategy not in STRATEGIES:
        raise ValueError("Unknown entry-point strategy.")
    target = validate_targets({"version": 1, "targets": [case_input["target"]]})[0]
    plan = case_input["plans"][strategy]
    stages = {s["id"]: s for s in target["stages"]}
    terminals, protected = roots(target)
    run, inject, skip = set(plan["execute"]), set(plan["inject"]), set(plan["skip"])
    if (run & inject or run & skip or inject & skip or run | inject | skip != set(stages)
            or not protected <= run or set(plan["terminal_outputs"]) != terminals
            or (strategy == "baseline" and (inject or skip))):
        raise ValueError("Invalid entry plan.")
    values, trace = {}, []
    for key, stage in stages.items():
        if key in skip:
            continue
        if key in inject:
            source_id = plan["inject"][key]["source_id"]
            output = deepcopy(case_input["artifacts"][source_id])
            trace.append({"stage": key, "kind": "injected", "source_id": source_id, "parents": []})
        else:
            if any(p not in values for p in stage["parents"]):
                raise ValueError("Entry plan left a required dependency unsatisfied.")
            output = execute_stage(deepcopy(stage), {p: deepcopy(values[p]) for p in stage["parents"]},
                                   deepcopy(target["input"]))
            trace.append({"stage": key, "kind": "executed", "parents": stage["parents"]})
        json.dumps(output, allow_nan=False, ensure_ascii=False)
        values[key] = deepcopy(output)
    return {"final_outputs": {key: values[key] for key in stages if key in terminals},
            "executed": [key for key in stages if key in run],
            "injected": {key: plan["inject"][key]["source_id"] for key in stages if key in inject},
            "skipped": [key for key in stages if key in skip], "trace": trace}
