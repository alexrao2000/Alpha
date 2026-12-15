"""Replay benchmark for evaluation generators, using Alpha's real methodology runner.

The generator receives only discovery evidence. The grader owns the holdout
snapshot and independent reference labels. No target repository is executed.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from copy import deepcopy
import json
from pathlib import Path
import re
from time import perf_counter

from .accounting import BudgetPolicy, BudgetStop, Controller, usage_summary, validate_prices
from .bootstrap import construct_suite, semantic_suite
from .meta_evaluation import reference_set
from .methodologies import fingerprint, matches, run_methodology, suggest_plan, validate_plan, validate_snapshot

ARMS = ("alpha-local", "alpha-semantic", "raw-llm")
KEY = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}")
VISIBLE = ("id", "name", "type", "input", "output", "metadata", "level", "latency",
           "totalUsage", "totalCost", "traceId", "sessionId", "environment")


def identifier(value):
    if not isinstance(value, str) or not KEY.fullmatch(value):
        raise ValueError("Use bounded, path-safe project and arm identifiers.")
    return value


def snapshot(raw):
    source = validate_snapshot(raw)
    source["rows"] = [{k: deepcopy(row[k]) for k in VISIBLE if k in row}
                      for row in source["rows"]]
    # Do not propagate arbitrary snapshot scope or source names to generators.
    source["scope"] = {}
    source["source"] = "benchmark evidence"
    if len(json.dumps(source, ensure_ascii=False, allow_nan=False).encode()) > 4_000_000:
        raise ValueError("Each benchmark snapshot must be at most 4 MB.")
    return source


def visible_hash(row):
    return fingerprint({k: v for k, v in row.items() if k not in ("id", "traceId", "sessionId")})


def prepare(manifest, references):
    if not isinstance(manifest, dict) or set(manifest) != {"version", "projects"} or manifest["version"] != 1:
        raise ValueError("Expected version-one benchmark manifest.")
    projects = manifest["projects"]
    if not isinstance(projects, list) or not 1 <= len(projects) <= 50:
        raise ValueError("Supply one to fifty benchmark projects.")
    if not isinstance(references, dict) or set(references) != {"reference_attested", "projects"} or references["reference_attested"] is not True:
        raise ValueError("Supply independent, explicitly attested reference outcomes.")
    labels = references["projects"]
    if not isinstance(labels, dict):
        raise ValueError("References must be keyed by project ID.")
    seen, families, prepared = set(), {}, []
    for entry in projects:
        if not isinstance(entry, dict) or set(entry) != {
                "id", "family", "partition", "industry", "task_difficulty",
                "evaluation_difficulty", "discovery", "evaluation"}:
            raise ValueError("Invalid benchmark project contract.")
        key, family = identifier(entry["id"]), identifier(entry["family"])
        if key in seen or entry["partition"] not in ("development", "holdout"):
            raise ValueError("Duplicate project ID or invalid project partition.")
        seen.add(key)
        if families.setdefault(family, entry["partition"]) != entry["partition"]:
            raise ValueError("Related project families cannot cross benchmark partitions.")
        for field in ("industry", "task_difficulty", "evaluation_difficulty"):
            if not isinstance(entry[field], str) or not entry[field].strip() or len(entry[field]) > 80:
                raise ValueError("Provide bounded benchmark classification fields.")
        discovery, evaluation = snapshot(entry["discovery"]), snapshot(entry["evaluation"])
        for field in ("id", "traceId", "sessionId"):
            if ({r[field] for r in discovery["rows"] if r.get(field)} &
                    {r[field] for r in evaluation["rows"] if r.get(field)}):
                raise ValueError("Discovery and evaluation observation groups overlap.")
        if {visible_hash(r) for r in discovery["rows"]} & {visible_hash(r) for r in evaluation["rows"]}:
            raise ValueError("Identical visible evidence cannot cross project splits.")
        private = labels.get(key)
        if not isinstance(private, list):
            raise ValueError("Supply private references for every project.")
        cleaned, modes = [], {}
        for label in private:
            if not isinstance(label, dict):
                raise ValueError("Invalid private reference.")
            mode = label.get("failure_mode", "unspecified")
            if not isinstance(mode, str) or not 1 <= len(mode) <= 100:
                raise ValueError("Invalid failure mode.")
            if not isinstance(label.get("observation_id"), str):
                raise ValueError("Reference labels need an observation ID.")
            modes[label["observation_id"]] = mode
            cleaned.append({k: v for k, v in label.items() if k != "failure_mode"})
        cases = reference_set(evaluation, cleaned)
        if len(cases) != len(evaluation["rows"]):
            raise ValueError("Every evaluation observation needs an independent label.")
        # Keep labels and evaluation rows out of the generation callback.
        prepared.append(({k: entry[k] for k in entry if k not in ("discovery", "evaluation")},
                         discovery, evaluation, cases, modes))
    if set(labels) != seen:
        raise ValueError("Private project references must exactly match the manifest.")
    return prepared


class MeteredBackend:
    def __init__(self, backend, controller, phase):
        self.backend, self.controller, self.phase = backend, controller, phase
        self.model = getattr(backend, "model", None)

    async def complete(self, *, schema, prompt):
        return await self.controller.call(
            lambda: self.backend.complete(schema=schema, prompt=prompt),
            model=self.model, role=self.phase)


async def generate(arm, discovery, backend):
    if arm == "raw-llm":
        result = await suggest_plan(discovery, "Generate evaluations for the observed application.", backend,
                                    include_examples=True)
        return [result["plan"]]
    plans = construct_suite(discovery)["plans"]
    if arm == "alpha-semantic":
        plans += [(await semantic_suite(discovery, backend))["plan"]]
    else:
        # An explicitly model-free baseline. Do not count unavailable LLM
        # checks as failed or claim to have executed them.
        plans = [{**p, "checks": [c for c in p["checks"] if c["kind"] not in ("llm", "human")]}
                 for p in plans]
        plans = [p for p in plans if p["checks"]]
    return plans


def metrics(records):
    counts = Counter(("problem_" if r["problem"] else "acceptable_") + r["prediction"] for r in records)
    p = sum(r["problem"] for r in records)
    n = len(records) - p
    recall = counts["problem_flag"] / p if p else None
    specificity = counts["acceptable_clear"] / n if n else None
    return {"observations": len(records), "counts": dict(counts), "recall": recall,
            "specificity": specificity,
            "false_alarm_rate": counts["acceptable_flag"] / n if n else None,
            "coverage": (1 - (counts["problem_abstain"] + counts["acceptable_abstain"]) / len(records)
                         if records else None),
            "balanced_accuracy": (recall + specificity) / 2 if p and n else None}


def grade(cases, modes, verdicts):
    records = []
    for case in cases:
        key = case["row"]["id"]
        statuses = [r["status"] for r in verdicts.get(key, [])]
        # Uncertainty signals are not correctness failures. A pass does not
        # cancel an unavailable/error/pending check. Missing checks abstain.
        correctness = [s for s in statuses if s not in ("signal", "clear")]
        prediction = ("flag" if "fail" in correctness else
                      "clear" if correctness and all(s == "pass" for s in correctness) else "abstain")
        records.append({"observation_id": key, "problem": case["problem"],
                        "failure_mode": modes[key], "prediction": prediction,
                        "statuses": dict(Counter(statuses)), "groups": case["groups"]})
    by_mode = defaultdict(list)
    for row in records:
        if row["problem"]:
            by_mode[row["failure_mode"]].append(row)
    return {**metrics(records), "records": records,
            "failure_modes": {k: metrics(v) for k, v in sorted(by_mode.items())}}


def write_json(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    tmp.replace(path)


async def benchmark(manifest, references, *, partition="development", arms=("alpha-local",),
                    backend=None, max_calls=0, max_tokens=None, prices=None, out=None,
                    generator=generate):
    projects = prepare(manifest, references)
    if partition not in ("development", "holdout"):
        raise ValueError("Choose a benchmark partition.")
    if not arms or len(arms) != len(set(arms)) or any(a not in ARMS for a in arms):
        raise ValueError("Choose unique supported experiment arms.")
    if type(max_calls) is not int or not 0 <= max_calls <= 500:
        raise ValueError("Set a per-project, per-arm call cap between zero and 500.")
    if any(a != "alpha-local" for a in arms) and (backend is None or max_calls < 1):
        raise ValueError("Model arms require an explicit backend and positive call cap.")
    policy = BudgetPolicy(max_calls=max(1, max_calls), max_tokens=max_tokens)
    prices = validate_prices(prices)
    selected = [p for p in projects if p[0]["partition"] == partition]
    if not selected:
        raise ValueError("No projects in the requested partition.")
    if out is not None:
        out = Path(out)
        out.mkdir(parents=True, exist_ok=False)
    report = {"version": 1, "partition": partition, "manifest_sha256": fingerprint(manifest),
              "references_sha256": fingerprint(references), "arms": list(arms),
              "max_calls_per_project_arm": max_calls, "max_tokens_per_project_arm": max_tokens,
              "maximum_model_calls": len(selected) * sum(a != "alpha-local" for a in arms) * max_calls,
              "projects": [], "status": "running"}
    if out:
        write_json(out / "report.json", report)
    for metadata, discovery, evaluation, cases, modes in selected:
        project = {**metadata, "discovery_sha256": fingerprint(discovery),
                   "evaluation_sha256": fingerprint(evaluation), "results": {}}
        report["projects"].append(project)
        for arm in arms:
            state = {}
            ledger_path = out / (metadata["id"] + "--" + arm + "--ledger.json") if out else None
            def persist():
                if ledger_path:
                    write_json(ledger_path, state)
            controller = Controller(policy, state, persist, prices=prices)
            generation_backend = MeteredBackend(backend, controller, "generation") if arm != "alpha-local" else None
            judge_backend = MeteredBackend(backend, controller, "evaluation") if arm != "alpha-local" else None
            start = perf_counter()
            result = {"status": "running", "plans": [], "runs": [], "grade": None}
            project["results"][arm] = result
            try:
                plans = [validate_plan(p) for p in await generator(arm, deepcopy(discovery), generation_backend)]
                if len(plans) > 10:
                    raise ValueError("Generator returned too many methodologies.")
                result["plans"] = plans
                result["suite_sha256"] = fingerprint(plans)
                result["generation_ms"] = (perf_counter() - start) * 1000
                if out:
                    # Persist the frozen suite before accessing evaluation evidence.
                    write_json(out / "report.json", report)
                verdicts = defaultdict(list)
                # Preflight the entire frozen suite, so a small request cap
                # cannot silently give early observations/criteria extra work.
                needs = [sum(c["kind"] == "llm" and r.get("output") is not None
                             and matches(r, plan["scope"]) and matches(r, c["scope"])
                             for r in evaluation["rows"] for c in plan["checks"])
                         for plan in plans]
                remaining = max_calls - len(controller.attempts)
                fits = bool(judge_backend) and sum(needs) <= remaining and max(needs, default=0) <= 50
                result["planned_judge_calls"] = sum(needs)
                if sum(needs) and not fits:
                    result["budget_stop"] = "Frozen suite exceeds remaining request budget or per-methodology limit."
                for plan, needed in zip(plans, needs):
                    allowed = needed if fits else 0
                    run = await run_methodology(plan, evaluation, backend=judge_backend,
                                                max_judgments=allowed)
                    for row in run["results"]:
                        verdicts[row["observation_id"]].append(row)
                    result["runs"].append(run)
                    if controller.stop_reason:
                        result["budget_stop"] = controller.stop_reason
                result["grade"] = grade(cases, modes, verdicts)
                statuses = Counter(r["status"] for run in result["runs"] for r in run["results"])
                result["status"] = ("incomplete" if not plans or statuses["error"] or statuses["unavailable"]
                                    or statuses["pending"] or controller.stop_reason
                                    or result["grade"]["coverage"] < 1 else "complete")
            except BudgetStop as exc:
                result.update(status="budget-stopped", error=str(exc))
            except (ValueError, OSError, RuntimeError, KeyError, TypeError):
                # Provider errors can contain secrets; leave the attempt ledger
                # intact and never turn a failed generator into a passing suite.
                result.update(status="error", error="Generation or methodology execution failed.")
            result["elapsed_ms"] = (perf_counter() - start) * 1000
            result["accounting"] = {phase: usage_summary(
                [a for a in controller.attempts if a["role"] == phase], controller.prices)
                for phase in ("generation", "evaluation")}
            if out:
                write_json(out / "report.json", report)
    report["status"] = "finished"
    def aggregate(projects, arm):
        rows = [p["results"][arm] for p in projects]
        scored = [r["grade"] for r in rows if r["grade"] is not None]
        return {"projects": len(rows), "scored_projects": len(scored),
                "statuses": dict(Counter(r["status"] for r in rows)),
                "macro_balanced_accuracy_scored": (sum(g["balanced_accuracy"] for g in scored) / len(scored)
                                                    if scored else None),
                "macro_balanced_accuracy_all": sum(g["balanced_accuracy"] for g in scored) / len(rows),
                "model_calls": sum(v["attempted_calls"] for r in rows for v in r["accounting"].values())}

    report["summary"] = {arm: aggregate(report["projects"], arm) for arm in arms}
    report["strata"] = {}
    for field in ("industry", "task_difficulty", "evaluation_difficulty"):
        buckets = defaultdict(list)
        for project in report["projects"]:
            buckets[project[field]].append(project)
        report["strata"][field] = {key: {arm: aggregate(items, arm) for arm in arms}
                                  for key, items in sorted(buckets.items())}
    report["limitations"] = [
        "Recorded observation-level benchmark; no live agent execution or source inspection.",
        "Reference independence and private data separation depend on the benchmark operator.",
        "Observed accuracy is descriptive, not statistical certification; related rows may be correlated.",
        "Holdout project families must be kept out of generator development; no cross-run holdout reservation yet.",
        "Per-project budget bounds model requests, not provider billing. Reported tokens may overshoot on the last request.",
        "Missing generated suites score zero in the all-project aggregate; incomplete evaluations remain visible.",
    ]
    if out:
        write_json(out / "report.json", report)
    return report
