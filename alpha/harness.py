"""Discover harness structure and run paired, fresh-state ablation experiments."""
from __future__ import annotations

import ast
from collections import Counter
from copy import deepcopy
from pathlib import Path
from typing import cast
import json
import os

from .adapters import load_adapter, Adapter
from .accounting import BudgetPolicy, usage_summary
from .backends import CodexBackend, FixtureBackend
from .contracts import JSON, Variant
from .engine import compare, experiment, summarize
from .project import files, read_source, TEST_FILE
from .transformations import validate_variants

MAX_COMPONENTS = 150
MAX_ADAPTERS = 30


def discover(root: str | Path, rows: list[JSON] | None = None) -> JSON:
    """Read-only discovery. Source candidates and span nesting are not bypass contracts."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError("Choose an existing project directory.")
    graphs: list[JSON] = []
    adapters = ["support"]
    nodes: dict[str, JSON] = {}
    edges: set[tuple[str, str]] = set()

    def add(key, name, kind, evidence):
        if key not in nodes and len(nodes) < MAX_COMPONENTS:
            nodes[key] = {"id": key, "name": name, "kind": kind, "evidence": evidence}

    for path in files(root):
        if path.suffix != ".py" or TEST_FILE.fullmatch(path.name):
            continue
        try:
            tree = ast.parse(read_source(path))
        except (SyntaxError, OSError):
            continue
        rel = path.relative_to(root).as_posix()
        # Static definitions are candidates only. Local direct calls are recorded
        # without interpreting dynamic dispatch, imported code or decorators.
        definitions = {n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        stage_words = {"agent", "task", "step", "node", "tool", "plan", "planner", "route", "router",
                       "retrieve", "retrieval", "memory", "review", "reviewer", "verify", "verification",
                       "reason", "reasoning", "execute", "executor", "workflow", "harness", "orchestrate"}
        candidates = {}
        for name, node in definitions.items():
            decorators = {d.id if isinstance(d, ast.Name) else d.attr if isinstance(d, ast.Attribute)
                          else d.func.id if isinstance(d, ast.Call) and isinstance(d.func, ast.Name)
                          else d.func.attr if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                          else "" for d in node.decorator_list}
            words = set(name.lower().split("_"))
            if words & stage_words or decorators & stage_words:
                key = f"{rel}:function:{name}"
                add(key, name, "source function candidate", f"{rel}:{node.lineno}")
                candidates[name] = key
        for name, key in candidates.items():
            for call in (n for n in ast.walk(definitions[name]) if isinstance(n, ast.Call)):
                if isinstance(call.func, ast.Name) and call.func.id in candidates and call.func.id != name:
                    edges.add((key, candidates[call.func.id]))
        # Literal graph registrations give stronger evidence than function names.
        for call in (n for n in ast.walk(tree) if isinstance(n, ast.Call)):
            if not isinstance(call.func, ast.Attribute) or not isinstance(call.func.value, ast.Name):
                continue
            args = call.args
            prefix = f"{rel}:{call.func.value.id}:"
            if call.func.attr == "add_node" and args and isinstance(args[0], ast.Constant) and isinstance(args[0].value, str):
                name = args[0].value
                add(prefix + name, name, "registered node", f"{rel}:{call.lineno}")
            if (call.func.attr == "add_edge" and len(args) >= 2
                    and isinstance(args[0], ast.Constant) and isinstance(args[1], ast.Constant)
                    and isinstance(args[0].value, str) and isinstance(args[1].value, str)):
                first, second = args[0].value, args[1].value
                edges.add((prefix + first, prefix + second))
    for i, (directory, folders, names) in enumerate(os.walk(root)):
        folders[:] = sorted(n for n in folders if not n.startswith(".") and
                            n not in {"node_modules", "vendor", "dist", "build", "__pycache__", "runs"})
        if i >= 400 or len(adapters) >= MAX_ADAPTERS:
            break
        if "adapter.json" not in names:
            continue
        path = Path(directory) / "adapter.json"
        if path.is_file() and not path.is_symlink():
            try:
                value = json.loads(read_source(path))
                if value.get("version") == 1 and {"variants", "runner", "grader", "cases"} <= value.keys():
                    adapters.append(path.relative_to(root).as_posix())
            except (ValueError, OSError, AttributeError):
                continue
    if nodes:
        graphs.append({"kind": "static source candidates and declared graph edges", "nodes": list(nodes.values()),
                       "edges": [{"from": a, "to": b} for a, b in sorted(edges) if a in nodes and b in nodes]})
    nodes = {}
    edges = set()
    by_id = {}
    counts: Counter[str] = Counter()
    if rows is not None and not isinstance(rows, list):
        raise ValueError("Trace rows must be a list.")
    for row in (rows or [])[:5000]:
        if not isinstance(row, dict):
            continue
        trace, span = row.get("traceId"), row.get("id")
        span_name, kind = row.get("name"), row.get("type", "SPAN")
        if not all(isinstance(x, str) and x for x in (trace, span, span_name, kind)):
            continue
        key = f"{kind}:{span_name}"
        add(key, span_name, kind, "observed span")
        if key in nodes:
            by_id[(trace, span)] = (key, row.get("parentObservationId"))
            counts[key] += 1
    for (trace, _), (key, parent) in by_id.items():
        if isinstance(parent, str) and (trace, parent) in by_id:
            edges.add((by_id[(trace, parent)][0], key))
    if nodes:
        graphs.append({"kind": "observed span nesting (not execution dependencies)",
                       "nodes": [{**node, "observations": counts[key]} for key, node in nodes.items()],
                       "edges": [{"from": a, "to": b} for a, b in sorted(edges)]})
    return {"adapters": adapters, "graphs": graphs,
            "note": "Observed and source-registered steps are discovery evidence, not permission to bypass code."}


def resolve_adapter(root: str | Path, identifier: str) -> Adapter:
    if identifier == "support":
        return load_adapter()
    root = Path(root).resolve()
    path = (root / identifier).resolve()
    if not path.is_relative_to(root) or path.name != "adapter.json" or not path.is_file():
        raise ValueError("Choose an adapter.json inside the project.")
    return load_adapter(path=path)


def describe(adapter: Adapter) -> JSON:
    baseline = adapter.variants[0]
    roles = baseline["roles"]
    supported: dict[str, Variant] = {}
    for variant in adapter.variants[1:]:
        removed = set(roles) - set(variant["roles"])
        if (len(removed) == 1 and set(variant) == {"id", "label", "roles"}
                and variant["roles"] == [r for r in roles if r not in removed]):
            supported.setdefault(next(iter(removed)), variant)
    # Adapter authors explicitly opt in to generated removals when their runner
    # implements the role-subset protocol. Never invent bypass behavior from spans.
    manifest = adapter.fingerprint.get("manifest", {})
    declared = manifest.get("ablation_roles", [])
    if not isinstance(declared, list) or any(not isinstance(r, str) or r not in roles for r in declared):
        raise ValueError("ablation_roles must contain known baseline roles.")
    for role in declared:
        if len(roles) > 1 and role not in supported:
            variant_id = "ablate-" + str(roles.index(role))
            if any(v["id"] == variant_id for v in adapter.variants):
                raise ValueError("Generated ablation ID collides with an adapter variant.")
            supported[role] = {"id": variant_id, "label": f"Remove {role}", "roles": [r for r in roles if r != role]}
    raw_id = manifest.get("raw_model_variant")
    raw = next((v for v in adapter.variants[1:] if v["id"] == raw_id), None)
    if raw_id is not None and raw is None:
        raise ValueError("raw_model_variant must name a declared non-baseline comparison.")
    return {"roles": [{"name": role, "variant": supported.get(role)} for role in roles],
            "baseline": baseline, "raw_model_variant": raw,
            "dataset": {split: sum(c["split"] == split for c in adapter.cases)
                        for split in ("discovery", "holdout")},
            "scripted": adapter.scripted or adapter.fingerprint.get("builtin") == "support",
            "fingerprint": adapter.fingerprint.get("manifest", {}).get("id", adapter.fingerprint.get("builtin", "adapter"))}


async def run_ablation(adapter: Adapter, *, roles: list[str], include_raw: bool = False,
                       trials: int = 1, limit: int = 5, concurrency: int = 4,
                       model: str | None = None, allow_live: bool = False,
                       max_calls: int = 100, deadline: int = 300,
                       prices: JSON | None = None) -> JSON:
    info = describe(adapter)
    if type(trials) is not int or not 1 <= trials <= 10 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("Use 1–10 trials and 1–100 cases per split.")
    if not isinstance(roles, list) or any(not isinstance(r, str) for r in roles) or len(set(roles)) != len(roles):
        raise ValueError("Select unique component names.")
    available = {r["name"]: r["variant"] for r in info["roles"] if r["variant"] is not None}
    if set(roles) - available.keys():
        raise ValueError("Selected component does not have a supported bypass.")
    if type(max_calls) is not int or not 1 <= max_calls <= 5000 or type(deadline) is not int or not 1 <= deadline <= 3600:
        raise ValueError("Explicit request and deadline budgets are required.")
    variants: list[Variant] = [deepcopy(info["baseline"])]
    variants.extend(deepcopy(available[r]) for r in roles)
    raw = info["raw_model_variant"]
    if include_raw:
        if raw is None:
            raise ValueError("No raw-model baseline is declared by this adapter.")
        if raw["id"] not in {v["id"] for v in variants}:
            variants.append(deepcopy(raw))
    if len(variants) <= 1 or len(variants) > 31 or len(variants) * limit * trials > 2000:
        raise ValueError("Select 1–30 comparisons, with at most 2000 discovery executions.")
    if not info["scripted"] and (allow_live is not True or not isinstance(model, str) or not model.strip()):
        raise ValueError("Live runs require a pinned model and explicit permission.")
    if info["scripted"] and model:
        raise ValueError("Scripted adapters do not execute models.")
    variants = validate_variants(variants, info["baseline"]["roles"], adapter.capabilities, adapter.rules)
    backend = FixtureBackend() if info["scripted"] else CodexBackend(model=model)
    report = await experiment(cases=adapter.cases, backend=backend, prompts=adapter.prompts,
                              variants=variants, run_task=adapter.run_task, fleet=adapter.fleet,
                              adapter_fingerprint=adapter.fingerprint, trials=trials, limit=limit,
                              concurrency=concurrency, scripted=info["scripted"],
                              budget=BudgetPolicy(max_calls=max_calls, deadline_seconds=deadline), prices=prices)
    baselines = [r for r in report["runs"] if r["split"] == "discovery" and r["variant"] == "baseline"]
    comparisons = []
    for variant in variants:
        runs = [r for r in report["runs"] if r["split"] == "discovery" and r["variant"] == variant["id"]]
        summary = summarize(runs)
        expected = min(limit, info["dataset"]["discovery"]) * trials
        paired = None
        if len(baselines) == len(runs) == expected:
            paired = compare(baselines, runs)
        removed = [r for r in info["baseline"]["roles"] if r not in variant["roles"]]
        relevant = [r for r in baselines if any(s["role"] in removed for s in r["trace"])]
        usage = usage_summary([a for r in runs for a in r.get("attempts", [])],
                              prices, scripted=info["scripted"])
        charged = [t.get("cost_usd") for r in runs for t in r["tools"] if t.get("chargeable")]
        estimated = usage["estimated_model_cost_usd"]
        if charged:
            estimated = (estimated + sum(cast(float, v) for v in charged) if estimated is not None
                         and all(isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 for v in charged) else None)
        comparisons.append({"estimated_cost_usd": estimated, "id": variant["id"], "label": variant["label"], "removed": removed,
                            "summary": summary, "paired": paired, "expected_runs": expected,
                            "baseline_executed_removed": len(relevant),
                            "holdout": report["assessments"].get(variant["id"])})
    observed_counts: Counter[str] = Counter()
    observed_edges: set[tuple[str, str]] = set()
    for run in baselines:
        by_step = {step.get("id"): step["role"] for step in run["trace"] if step.get("id")}
        for step in run["trace"]:
            observed_counts[step["role"]] += 1
            observed_edges.update((by_step[parent], step["role"])
                                  for parent in step.get("parent_ids", []) if parent in by_step)
    observed = {"nodes": [{"name": name, "observations": count}
                          for name, count in sorted(observed_counts.items())],
                "edges": [{"from": a, "to": b} for a, b in sorted(observed_edges)]}
    return {"harness": info, "comparisons": comparisons, "experiment": report, "observed_baseline": observed}
