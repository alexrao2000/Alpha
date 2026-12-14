"""Zero-configuration, local discovery of runnable evaluation suites.

Observed shapes and performance quantiles are hypotheses, not a product
specification or independent ground truth. Never send telemetry to a model
unless the operator has explicitly enabled semantic generation.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import math
from pathlib import Path

from . import langfuse_source as lf
from .decisions import analyze_decision
from .methodologies import (FIELD_PATTERN, MISSING, field, fingerprint, number,
                            validate_plan, validate_snapshot, suggest_plan, matches)

MAX_OPERATIONS = 8
MAX_SHAPE_FIELDS = 4


def project_identity(otel_file=None):
    if otel_file is not None:
        return fingerprint({"otlp_file": str(Path(otel_file).resolve())})[:20]
    host, public, _secret = lf.connection_settings()
    return fingerprint({"host": host, "public": public})[:20]


def default_database(otel_file=None):
    base = Path.home() / ".alpha"
    if otel_file is not None or lf.configured():
        return base / ("workbench-" + project_identity(otel_file) + ".sqlite")
    return base / "workbench.sqlite"


def repeated_operations(rows):
    """Surface repeated model or tool activity worth testing against a replay."""
    within_trace = Counter()
    for row in rows:
        trace, name, kind = (row.get(key) for key in ("traceId", "name", "type"))
        if kind in ("GENERATION", "TOOL") and all(isinstance(part, str) and part for part in (trace, name)):
            within_trace[(trace, name, kind)] += 1
    by_operation = Counter((name, kind) for (_, name, kind), count in within_trace.items() if count > 1)
    return [{"name": name, "type": kind, "traces": count}
            for (name, kind), count in by_operation.most_common(5)]


def json_type(value):
    if value is None:
        return "null"
    if type(value) is bool:
        return "boolean"
    if number(value):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return None


def candidate_paths(value, prefix, depth=0):
    if not isinstance(value, dict) or depth > 2:
        return
    for key, item in value.items():
        if isinstance(key, str) and FIELD_PATTERN.fullmatch(key) and "." not in key:
            path = prefix + "." + key
            yield path
            yield from candidate_paths(item, path, depth + 1)


def usable_scope(row):
    # Exact-match scopes must be representable in the editor. Don't invent
    # grouping labels for unnamed observations.
    return {k: v for k in ("name", "type") if isinstance((v := row.get(k)), str)
            and v and len(v) <= 500 and v == v.strip()}


def profile(snapshot):
    rows = validate_snapshot(snapshot)["rows"]
    buckets = defaultdict(list)
    for row in rows:
        scope = usable_scope(row)
        buckets[tuple(sorted(scope.items()))].append(row)
    # Prefer substantive, observed operations; limit high-cardinality names.
    # A partial scope (for example an unnamed observation of a named type)
    # matches all rows of that type. Profile its actual scope, not just the
    # incomplete-name bucket, so inferred contracts use the same population.
    scoped = [(key, [r for r in rows if matches(r, dict(key))]) for key in buckets]
    ordered = sorted(scoped, key=lambda entry: (-len(entry[1]), entry[0]))
    selected = ordered[:MAX_OPERATIONS]
    return selected, len(ordered) - len(selected)


def check(kind, path, label, **kwargs):
    data = {"kind": kind, "field": path, "label": label[:160], **kwargs}
    return {"id": "auto-" + fingerprint(data)[:16], **data}


def percentile(values, quantile):
    values = sorted(values)
    return values[max(0, math.ceil(quantile * len(values)) - 1)]


def decision_path(path, rows):
    values = [field(r, path) for r in rows]
    present = [v for v in values if v is not MISSING and v is not None]
    if not present:
        return False
    # A numeric object is not automatically a categorical distribution:
    # require an explicit semantic name or a structured decision record.
    key = path.rsplit(".", 1)[-1].lower()
    named = any(s in key for s in ("probab", "decision", "distribution", "confidence"))
    if not named and not any(isinstance(v, dict) and "probabilities" in v for v in present):
        return False
    try:
        for value in present:
            record = value if isinstance(value, dict) and "probabilities" in value else {"probabilities": value}
            analyze_decision(record)
    except (ValueError, TypeError, KeyError):
        return False
    return True


def operation_plan(scope, rows):
    name = scope.get("name") or scope.get("type") or "Unnamed operations"
    kind = scope.get("type", "").upper()
    checks = []
    if any(r.get("level") in ("DEBUG", "DEFAULT", "WARNING", "ERROR") for r in rows):
        checks.append(check("not_equals", "level", "No recorded ERROR level", value="ERROR"))
    for key, label in (("latency", "Latency (seconds)"), ("totalUsage", "Reported tokens"),
                       ("totalCost", "Reported observation cost")):
        vals = [r[key] for r in rows if number(r.get(key)) and r[key] >= 0]
        if len(vals) >= 5:
            checks.append(check("max", key, label + " · observed sample p95 (review threshold)",
                                value=percentile(vals, .95)))
    # Infer shape only from a consistent sample, not from a single execution.
    outputs = [r["output"] for r in rows if r.get("output") is not None]
    if len(outputs) >= 2 and len(outputs) / len(rows) >= .8 and kind not in ("EVENT", "EMBEDDING"):
        types = Counter(json_type(v) for v in outputs)
        common, count = types.most_common(1)[0]
        if common and count == len(outputs):
            checks.append(check("type", "output", "Observed output type: " + common, value=common))
        if all(v != "" and v != [] and v != {} for v in outputs):
            checks.append(check("required", "output", "Expected captured output present"))
        if len(outputs) >= 3 and all(isinstance(v, dict) for v in outputs):
            shared = set.intersection(*(set(v) for v in outputs))
            for key in sorted(k for k in shared if isinstance(k, str) and "." not in k
                              and FIELD_PATTERN.fullmatch(k))[:MAX_SHAPE_FIELDS]:
                field_types = {json_type(v[key]) for v in outputs}
                if len(field_types) == 1 and None not in field_types:
                    checks.append(check("type", "output." + key, "Observed output field type: " + key,
                                        value=next(iter(field_types))))
    paths = set()
    for row in rows:
        for root in ("metadata", "output"):
            paths.update(candidate_paths(row.get(root), root))
    # Restrict search to likely decision telemetry before inspecting values.
    candidates = [p for p in sorted(paths) if any(s in p.lower() for s in
                  ("decision", "probab", "distribution", "confidence", "routing", "classifier"))]
    selected_decisions = []
    for path in candidates[:100]:
        if any(path.startswith(parent + ".") for parent in selected_decisions):
            continue
        if decision_path(path, rows):
            selected_decisions.append(path)
            checks.append(check("decision", path, "Decision uncertainty · " + path,
                                value={"min_probability": .6, "min_margin": .15}))
            if sum(c["kind"] == "decision" for c in checks) >= 3:
                break
    if outputs and kind not in ("EVENT", "EMBEDDING"):
        rubric = {
            "TOOL": "Does the captured tool result correspond to its recorded arguments and intended operation? Flag explicit errors or contradictions. Do not infer a successful external side effect from a plausible response.",
            "RETRIEVER": "Does the retrieved content address the recorded query? Distinguish relevance from factual correctness; return unavailable when evidence is insufficient.",
            "AGENT": "Does the recorded result address the task and respect its explicit constraints? Do not assume unrecorded actions succeeded.",
            "GENERATION": "Does the recorded response address the captured request, follow its constraints and avoid unsupported claims? Return unavailable where correctness cannot be verified.",
        }.get(kind, "Does the recorded output satisfy the visible input and intended operation? Flag material inconsistencies and return unavailable when evidence is insufficient.")
        checks.append(check("llm", "", "Optional semantic review of " + name, rubric=rubric))
    if not checks:
        checks.append(check("human", "", "Inspect " + name, rubric="Review whether the recorded observation contains adequate evidence of its intended behavior. Do not infer unrecorded outcomes."))
    return validate_plan({"title": ("Auto · " + name + (" / " + kind if kind and kind != name else ""))[:160],
                          "description": ("Automatically discovered from " + str(len(rows)) +
                                          " recorded observations. Shape and thresholds are provisional; semantic checks require consent."),
                          "scope": scope, "checks": checks})


def construct_suite(snapshot):
    operations, omitted = profile(snapshot)
    plans = [operation_plan(dict(scope), rows) for scope, rows in operations]
    return {"plans": plans, "omitted_operations": omitted,
            "operation_count": len(operations), "observation_count": len(snapshot["rows"])}


def structure_key(plan):
    # Compare discovered structure without sample-size wording or changing
    # p95 values. Preserve the first generated performance baseline.
    checks = []
    for c in plan["checks"]:
        value = {k: v for k, v in c.items() if k != "id"}
        if c["kind"] == "max" and c["field"] in ("latency", "totalUsage", "totalCost"):
            value.pop("value", None)
        checks.append(value)
    return fingerprint({"scope": plan["scope"], "checks": checks})


async def semantic_suite(snapshot, backend):
    """Optional single-call semantic draft. Reject absent fields/scopes."""
    result = await suggest_plan(snapshot,
        "Inspect the existing project telemetry. Generate system-specific evaluation criteria for the actual named operations and visible inputs/outputs. Prefer testable behavior, tool arguments/results, output contracts, and domain-specific quality rubrics. Avoid generic tests already covered by operational telemetry. Do not assume unseen requirements.",
        backend, include_examples=True)
    plan = result["plan"]
    rows = snapshot["rows"]
    usable = []
    for item in plan["checks"]:
        scoped = [r for r in rows if matches(r, plan["scope"]) and matches(r, item["scope"])]
        if not scoped:
            continue
        if item["kind"] not in ("llm", "human") and not any(field(r, item["field"]) is not MISSING for r in scoped):
            continue
        usable.append(item)
    if not usable:
        raise ValueError("Semantic draft did not contain checks grounded in captured fields or operations.")
    result["plan"] = validate_plan({**plan, "title": ("Auto · " + plan["title"])[:160], "checks": usable})
    return result
