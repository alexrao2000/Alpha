"""Local-only evaluation workbench, with immutable snapshots and plan revisions."""
from __future__ import annotations

import asyncio
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
from urllib.parse import urlsplit
import uuid
import webbrowser

from . import langfuse_source as lf
from . import otlp_source
from . import bootstrap as boot
from .backends import CodexBackend
from .meta_evaluation import (reference_set, groups, optimize, compare_holdout,
                              semantic_checks, validate_fields)
from .methodologies import matches, number
from .methodologies import (fingerprint, inventory, now, record_human,
                            run_methodology, starter_plan, suggest_plan,
                            validate_plan, validate_snapshot)

MAX_REQUEST = 30 * 1024 * 1024
TABLES = ("snapshots", "plans", "runs", "cycles", "bootstraps", "harness_runs")


class WorkbenchStore:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Create the private local database before sqlite opens it.
        if not self.path.exists():
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
            except FileExistsError:
                pass
        with self.connect() as conn:
            for table in TABLES:
                conn.execute(f"CREATE TABLE IF NOT EXISTS {table} (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    def put(self, table, data):
        if table not in TABLES:
            raise ValueError("Unknown record type.")
        key = uuid.uuid4().hex
        item = {**data, "id": key, "created_at": now()}
        with self.connect() as conn:
            conn.execute(f"INSERT INTO {table} VALUES (?, ?)",
                         (key, json.dumps(item, ensure_ascii=False, allow_nan=False)))
        return item

    def get(self, table, key):
        if table not in TABLES or not isinstance(key, str):
            raise ValueError("Unknown record.")
        with self.connect() as conn:
            row = conn.execute(f"SELECT data FROM {table} WHERE id=?", (key,)).fetchone()
        if row is None:
            raise ValueError("Record not found.")
        return json.loads(row[0])

    def list(self, table):
        if table not in TABLES:
            raise ValueError("Unknown record type.")
        with self.connect() as conn:
            rows = conn.execute(f"SELECT data FROM {table} ORDER BY rowid DESC").fetchall()
        return [json.loads(row[0]) for row in rows]

    def add_snapshot(self, snapshot, title):
        snapshot = validate_snapshot(snapshot)
        if not isinstance(title, str) or not title.strip() or len(title) > 160:
            raise ValueError("Snapshot needs a title of at most 160 characters.")
        return self.put("snapshots", {"title": title.strip(), "snapshot": snapshot,
                                      "sha256": fingerprint(snapshot), "inventory": inventory(snapshot)})

    def add_plan(self, plan, parent=None):
        plan = validate_plan(plan)
        if parent is not None:
            previous = self.get("plans", parent)
            family = previous["family"]
            revision = max(p["revision"] for p in self.list("plans") if p["family"] == family) + 1
        else:
            family, revision = uuid.uuid4().hex, 1
        return self.put("plans", {"family": family, "revision": revision, "parent": parent,
                                  "plan": plan, "sha256": fingerprint(plan)})

    def human_review(self, key, observation_id, check_id, status, reason):
        # Hold a write transaction across the read/modify/write to retain history.
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT data FROM runs WHERE id=?", (key,)).fetchone()
            if row is None:
                raise ValueError("Run not found.")
            run = record_human(json.loads(row[0]), observation_id, check_id, status, reason)
            conn.execute("UPDATE runs SET data=? WHERE id=?",
                         (json.dumps(run, ensure_ascii=False, allow_nan=False), key))
        return run

    def update_cycle(self, key, expected, changes):
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT data FROM cycles WHERE id=?", (key,)).fetchone()
            if row is None:
                raise ValueError("Cycle not found.")
            cycle = json.loads(row[0])
            if cycle["status"] != expected:
                raise ValueError("Cycle is no longer in the required state.")
            cycle.update(changes)
            conn.execute("UPDATE cycles SET data=? WHERE id=?",
                         (json.dumps(cycle, ensure_ascii=False, allow_nan=False), key))
        return cycle

    def reserve_cycle(self, data):
        # Check prior reservations and insert atomically, even when two local
        # server processes use the same database.
        key = uuid.uuid4().hex
        item = {**data, "id": key, "created_at": now()}
        reserved = set(item["holdout_groups"])
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            for row in conn.execute("SELECT data FROM cycles"):
                if reserved & (set(json.loads(row[0])["holdout_groups"]) | set(json.loads(row[0]).get("discovery_groups", []))):
                    raise ValueError("Holdout overlaps a previously reserved cycle. Select fresh task units.")
            conn.execute("INSERT INTO cycles VALUES (?, ?)",
                         (key, json.dumps(item, ensure_ascii=False, allow_nan=False)))
        return item

    def index(self, *, check_langfuse=True):
        snapshots = [{k: v for k, v in s.items() if k != "snapshot"} |
                     {"source": s["snapshot"]["source"], "truncated": s["snapshot"]["truncated"],
                      "content_included": s["snapshot"]["content_included"]}
                     for s in self.list("snapshots")]
        from .meta_methods import validation_plan
        plans = [{**p, "meta_validation": validation_plan(p["plan"])} for p in self.list("plans")]
        runs = [{k: v for k, v in r.items() if k not in ("results", "methodology", "judge_usage")}
                for r in self.list("runs")]
        cycles = [{k: v for k, v in c.items() if k in ("id", "created_at", "title", "status",
                   "baseline_plan_id", "discovery_snapshot_id", "holdout_snapshot_id", "adopted_plan_id")}
                  for c in self.list("cycles")]
        return {"snapshots": snapshots, "plans": plans, "runs": runs, "cycles": cycles,
                "langfuse_configured": check_langfuse and lf.configured(),
                "harness_runs": [{k: r[k] for k in ("id", "title", "created_at", "status")}
                                 for r in self.list("harness_runs")]}


def public_cycle(cycle):
    # The discovery UI does not expose the frozen holdout labels before the
    # validation action. This is procedural isolation, not access control
    # against the local operator, who owns the underlying database.
    return {k: v for k, v in cycle.items() if k not in ("holdout_labels", "holdout_groups", "discovery_groups")}


def sample_snapshot():
    return {"source": "synthetic-demo", "scope": {}, "rows": [
        {"id": "sample-1", "traceId": "t1", "name": "support", "type": "GENERATION",
         "level": "DEFAULT", "latency": 1.2, "totalUsage": 120, "totalCost": .002,
         "input": "Where is my order?", "output": {"answer": "Your order ships tomorrow."},
         "metadata": {"decision": {"easy": .8, "medium": .15, "hard": .05}}},
        {"id": "sample-2", "traceId": "t2", "name": "support", "type": "GENERATION",
         "level": "DEFAULT", "latency": 5.1, "totalUsage": 400, "totalCost": .009,
         "input": "Can I return a damaged item?", "output": {"answer": "Contact support."},
         "metadata": {"decision": {"easy": .4, "medium": .35, "hard": .25}}},
        {"id": "sample-3", "traceId": "t3", "name": "support", "type": "GENERATION",
         "level": "ERROR", "latency": 2.4, "totalUsage": 80, "totalCost": .001,
         "input": "Cancel my order", "output": None},
    ]}


class Workbench:
    def __init__(self, store, model=None, *, otel_file=None, project_root=None, source_only=False):
        self.store, self.model = store, model
        self.otel_file = Path(otel_file).resolve() if otel_file is not None else None
        self.project_root = project_root
        self.source_only = source_only
        self.project = None
        self.lock = threading.Lock()
        self.startup = {"status": "idle"}
        self.startup_options = {"include_content": True, "semantic": False, "days": 30, "limit": 100}

    def discover_project(self, *, include_content=True, semantic=False, days=30, limit=100):
        """Read a bounded project sample and persist a suite without replacing edits."""
        if self.project_root is not None:
            from .project import inspect_project
            self.project = inspect_project(self.project_root, otel_file=self.otel_file, source_only=self.source_only)
            if self.source_only or (self.otel_file is None and not lf.configured()):
                return {"status": "source", "message": "Review the evaluation candidates found in source and tests."}
        project = boot.project_identity(self.otel_file)
        if self.otel_file is not None:
            raw = otlp_source.import_traces(self.otel_file, limit=limit)
            include_content = False
            title = "OpenTelemetry trace file"
            empty = "No spans in the OTLP file. Export traces, then rediscover."
        else:
            try:
                raw = lf.import_observations(days=days, limit=limit, include_content=include_content)
            except ValueError as exc:
                if not str(exc).startswith(("Langfuse returned HTTP 404;", "Langfuse returned HTTP 405;")):
                    raise
                raw = lf.import_observations(days=days, limit=limit, include_content=include_content,
                                             api_version="v1")
            title = "Langfuse · automatic discovery"
            empty = "No recent observations. Send a trace to Langfuse or widen the lookback in Data."
        if not raw["rows"]:
            return {"status": "empty", "message": empty}
        from .modalities import attach_observations
        if self.project is not None:
            self.project["modality_profile"] = attach_observations(self.project.get("modality_profile"), raw["rows"])
        result = boot.construct_suite(raw)
        sample = raw if self.otel_file is not None else {
            "rows": raw["rows"], "api_version": raw["api_version"], "content": include_content,
        }
        sample_key = fingerprint(sample)
        previous = [r for r in self.store.list("bootstraps") if r["project"] == project]
        same = next((r for r in previous if r["sample_key"] == sample_key), None)
        source = self.store.get("snapshots", same["snapshot_id"]) if same else self.store.add_snapshot(raw, title)
        # Reuse generated families if their structure is unchanged. The most
        # recent saved revision is selected, including the operator's edits.
        existing = {}
        for record in reversed(previous):
            existing.update({p["structure"]: p["plan_id"] for p in record["plans"]})
        saved_plans = self.store.list("plans")
        entries = []
        def add(plan, structure):
            if structure in existing:
                base = self.store.get("plans", existing[structure])
                latest = max((p for p in saved_plans if p["family"] == base["family"]),
                             key=lambda p: p["revision"], default=base)
                record = latest
            else:
                record = self.store.add_plan(plan)
            entries.append({"structure": structure, "plan_id": record["id"],
                            "title": record["plan"]["title"]})
        for plan in result["plans"]:
            add(plan, boot.structure_key(plan))
        semantic_note = None
        if semantic:
            if not include_content:
                semantic_note = "AI discovery requires captured content; local suite generated instead."
            else:
                prior_semantic = next((r for r in previous if r["sample_key"] == sample_key and
                                      r.get("semantic_structure")), None)
                try:
                    if prior_semantic:
                        structure = prior_semantic["semantic_structure"]
                        plan = self.store.get("plans", existing[structure])["plan"]
                    else:
                        generated = asyncio.run(boot.semantic_suite(raw, CodexBackend(self.model)))
                        plan = generated["plan"]
                        structure = "semantic-" + boot.structure_key(plan)
                    add(plan, structure)
                    semantic_note = "Optional AI methodology included."
                except Exception:
                    # The local suite remains usable even if a provider is unavailable.
                    semantic_note = "AI draft unavailable; local suite generated instead."
        record = self.store.put("bootstraps", {"project": project, "sample_key": sample_key,
            "snapshot_id": source["id"], "plans": entries, "semantic_structure":
            next((p["structure"] for p in entries if p["structure"].startswith("semantic-")), None),
            "observation_count": result["observation_count"], "operation_count": result["operation_count"],
            "omitted_operations": result["omitted_operations"], "content_included": include_content,
            "api_version": raw.get("api_version"), "truncated": raw["truncated"], "semantic_note": semantic_note,
            "replay_candidates": boot.repeated_operations(raw["rows"])})
        return {"status": "ready", **{k: v for k, v in record.items() if k not in ("project", "sample_key")}}

    def initialize(self):
        with self.lock:
            self.startup = {"status": "loading"}
            try:
                if self.project_root is None and self.otel_file is None and not lf.configured():
                    self.startup = {"status": "unconfigured", "message": "No complete Langfuse credentials found in the environment or current project."}
                else:
                    self.startup = self.discover_project(**self.startup_options)
            except (ValueError, OSError) as exc:
                self.startup = {"status": "error", "message": str(exc)[:300]}
            except Exception:
                self.startup = {"status": "error", "message": "Automatic discovery failed. Try importing in Data."}
        return self.startup

    def action(self, route, data):
        if not isinstance(data, dict):
            raise ValueError("Request must be a JSON object.")
        if route.startswith("/api/harness/"):
            from .harness import discover, describe, resolve_adapter, run_ablation
            root = Path(self.project_root or Path.cwd())
            if route == "/api/harness/discover":
                rows = (self.store.get("snapshots", data["snapshot_id"])["snapshot"]["rows"]
                        if data.get("snapshot_id") else [])
                return discover(root, rows)
            identifier = data.get("adapter", "support")
            adapter = resolve_adapter(root, identifier)
            if route == "/api/harness/describe":
                return describe(adapter)
            if route == "/api/harness/run":
                if data.get("trusted") is not True:
                    raise ValueError("Confirm that this adapter is trusted and uses test resources.")
                info = describe(adapter)
                if self.source_only and not info["scripted"]:
                    raise ValueError("Source-only mode does not permit live model execution.")
                result = asyncio.run(run_ablation(
                    adapter, roles=data.get("roles", []), include_raw=data.get("include_raw") is True,
                    trials=data.get("trials", 1), limit=data.get("limit", 5),
                    concurrency=data.get("concurrency", 4), model=data.get("model"),
                    allow_live=data.get("allow_live") is True, max_calls=data.get("max_calls", 100),
                    deadline=data.get("deadline", 300), prices=data.get("prices")))
                return self.store.put("harness_runs", {"title": identifier,
                    "status": result["experiment"]["status"], **result})
            raise ValueError("Unknown harness action.")
        if route == "/api/bootstrap/refresh":
            # The HTTP handler already owns the action lock.
            try:
                self.startup = self.discover_project(**self.startup_options)
            except (ValueError, OSError) as exc:
                self.startup = {"status": "error", "message": str(exc)[:300]}
            return self.startup
        if route == "/api/bootstrap/run":
            if self.source_only:
                raise ValueError("Restart without --source-only to run a telemetry suite.")
            record = self.store.get("bootstraps", data["bootstrap_id"])
            if record["project"] != boot.project_identity(self.otel_file):
                raise ValueError("This suite belongs to a different trace source.")
            source = self.store.get("snapshots", record["snapshot_id"])
            results = []
            saved_plans = self.store.list("plans")
            for entry in record["plans"]:
                base = self.store.get("plans", entry["plan_id"])
                saved = max((p for p in saved_plans if p["family"] == base["family"]),
                            key=lambda p: p["revision"], default=base)
                result = asyncio.run(run_methodology(saved["plan"], source["snapshot"],
                                                     max_judgments=0, limit=500))
                item = self.store.put("runs", {**result, "plan_id": saved["id"],
                    "snapshot_id": source["id"], "title": saved["plan"]["title"],
                    "revision": saved["revision"]})
                results.append({"id": item["id"], "title": item["title"], "summary": item["summary"]})
            return {"runs": results, "model_calls": 0}
        if route == "/api/snapshot/demo":
            return self.store.add_snapshot(sample_snapshot(), "Synthetic demo")
        if route == "/api/snapshot/import":
            return self.store.add_snapshot(data["snapshot"], data.get("title", "Imported observations"))
        if route == "/api/snapshot/langfuse":
            if self.source_only:
                raise ValueError("Restart without --source-only to import telemetry.")
            allowed = {"days", "limit", "name", "observation_type", "include_content", "api_version"}
            if set(data) - allowed - {"title"}:
                raise ValueError("Unknown import option.")
            snapshot = lf.import_observations(**{k: v for k, v in data.items() if k in allowed})
            return self.store.add_snapshot(snapshot, data.get("title", "Langfuse observations"))
        if route == "/api/plan/suggest":
            snapshot = self.store.get("snapshots", data["snapshot_id"])["snapshot"]
            if data.get("llm") is True:
                return asyncio.run(suggest_plan(snapshot, data.get("goal", ""), CodexBackend(self.model),
                                                include_examples=data.get("include_examples") is True))
            return {"plan": starter_plan(snapshot, data.get("goal", "")), "model": None}
        if route == "/api/plan/save":
            return self.store.add_plan(data["plan"], data.get("parent"))
        if route == "/api/run":
            saved = self.store.get("plans", data["plan_id"])
            source = self.store.get("snapshots", data["snapshot_id"])
            budget = data.get("max_judgments", 0)
            if type(budget) is not int or not 0 <= budget <= 50:
                raise ValueError("Judge budget must be an integer between 0 and 50.")
            if budget and data.get("allow_llm") is not True:
                raise ValueError("Explicitly allow model judging before using a positive budget.")
            result = asyncio.run(run_methodology(saved["plan"], source["snapshot"],
                backend=CodexBackend(self.model) if budget else None, max_judgments=budget,
                limit=data.get("limit", 500)))
            return self.store.put("runs", {**result, "plan_id": saved["id"], "snapshot_id": source["id"],
                                           "title": saved["plan"]["title"], "revision": saved["revision"]})
        if route == "/api/cycle/demo":
            # Deliberately constructed cases: useful for testing mechanics only.
            demo_id = uuid.uuid4().hex[:12]
            def examples(split):
                rows, labels = [], []
                for i, corrections in enumerate((0, 0, 0, 1, 2, 3)):
                    key = "meta-demo-" + demo_id + "-" + split + "-" + str(i)
                    rows.append({"id": key, "traceId": key, "name": "support",
                                 "input": "Resolve support request", "output": {"answer": "Response"},
                                 "metadata": {"correction_count": corrections}, "latency": 1.0})
                    labels.append({"observation_id": key, "problem": corrections >= 2,
                                   "reason": "Authored synthetic reference, not independently observed."})
                return self.store.add_snapshot({"source": "synthetic-demo", "rows": rows},
                                               "Meta demo " + split), labels
            ds, dl = examples("discovery")
            hs, hl = examples("holdout")
            plan = self.store.add_plan({"title": "Meta demo: output presence", "checks": [
                {"id": "output", "label": "Output present", "kind": "required", "field": "output"}]})
            return {"plan_id": plan["id"], "discovery_snapshot_id": ds["id"],
                    "holdout_snapshot_id": hs["id"], "discovery_labels": dl, "holdout_labels": hl,
                    "fields": ["metadata.correction_count"]}
        if route == "/api/cycle/discover":
            saved = self.store.get("plans", data["plan_id"])
            discovery_source = self.store.get("snapshots", data["discovery_snapshot_id"])
            holdout_source = self.store.get("snapshots", data["holdout_snapshot_id"])
            if discovery_source["id"] == holdout_source["id"]:
                raise ValueError("Choose separate discovery and holdout snapshots.")
            discovery = reference_set(discovery_source["snapshot"], data["discovery_labels"])
            holdout = reference_set(holdout_source["snapshot"], data["holdout_labels"])
            if groups(discovery) & groups(holdout):
                raise ValueError("Discovery and holdout overlap by observation, trace, session or task unit.")
            if not all(matches(c["row"], saved["plan"]["scope"]) for c in holdout):
                raise ValueError("Holdout references must be within the baseline scope.")
            # Reserve fresh holdout units only if there is a frozen candidate.
            # Reject overlap early as well to avoid unnecessary model calls.
            held = groups(holdout)
            if any(held & (set(c["holdout_groups"]) | set(c.get("discovery_groups", []))) for c in self.store.list("cycles")):
                raise ValueError("Holdout overlaps a previously reserved cycle.")
            fields = validate_fields(data["fields"])
            tolerance = data.get("tolerance", .05)
            min_units = data.get("min_units", 20)
            confidence = data.get("confidence", .95)
            if (not number(tolerance) or not 0 <= tolerance <= 1 or
                    not number(confidence) or not 0 < confidence < 1 or
                    type(min_units) is not int or min_units < 2):
                raise ValueError("Invalid predeclared validation policy.")
            scripted = any(s["snapshot"]["source"].lower().startswith(("synthetic", "fixture", "scripted"))
                           for s in (discovery_source, holdout_source))
            # Demo labels are intentionally authored rather than independent.
            # Do not ask the operator to falsely attest to independent evidence.
            if not scripted and data.get("reference_attested") is not True:
                raise ValueError("Confirm reference judgments were supplied independently of evaluator verdicts.")
            semantic = None
            if data.get("llm") is True:
                if data.get("allow_examples") is not True:
                    raise ValueError("Allow sending labeled discovery examples to the model explicitly.")
                semantic = asyncio.run(semantic_checks(saved["plan"], discovery, fields,
                                                       CodexBackend(self.model)))
            result = optimize(saved["plan"], discovery, fields, max_false_alarm_increase=tolerance,
                              extra_checks=semantic["checks"] if semantic else ())
            if result["candidate"] is None:
                # Even an unsuccessful search exposes discovery examples; log
                # those units, but do not reserve an unused holdout.
                record = self.store.reserve_cycle({
                    "title": saved["plan"]["title"], "status": "no_candidate",
                    "baseline_plan_id": saved["id"], "baseline": saved["plan"],
                    "discovery_snapshot_id": discovery_source["id"],
                    "discovery_snapshot_sha256": discovery_source["sha256"],
                    "discovery_labels": data["discovery_labels"],
                    "discovery_groups": sorted(groups(discovery)), "holdout_groups": [],
                    "fields": fields, "discovery": result, "candidate": None,
                    "policy": {"tolerance": tolerance, "min_units": min_units, "confidence": confidence},
                    "semantic": semantic, "reference_attested": data.get("reference_attested") is True,
                    "scripted": scripted, "message": "No proposed check improved discovery detection within the guardrails."})
                return public_cycle(record)
            record = self.store.reserve_cycle({
                "title": saved["plan"]["title"], "status": "frozen",
                "baseline_plan_id": saved["id"], "baseline": saved["plan"],
                "baseline_sha256": fingerprint(saved["plan"]),
                "discovery_snapshot_id": discovery_source["id"],
                "holdout_snapshot_id": holdout_source["id"],
                "discovery_snapshot_sha256": discovery_source["sha256"],
                "holdout_snapshot_sha256": holdout_source["sha256"],
                "discovery_labels": data["discovery_labels"], "holdout_labels": data["holdout_labels"],
                "holdout_groups": sorted(held), "discovery_groups": sorted(groups(discovery)),
                "fields": fields, "discovery": result,
                "candidate": result["candidate"], "candidate_sha256": result["candidate_sha256"],
                "policy": {"tolerance": tolerance, "min_units": min_units, "confidence": confidence},
                "semantic": semantic, "reference_attested": data.get("reference_attested") is True,
                "scripted": scripted})
            return public_cycle(record)
        if route == "/api/cycle/validate":
            cycle = self.store.get("cycles", data["cycle_id"])
            if cycle["status"] != "frozen":
                raise ValueError("This holdout has already been evaluated.")
            if (fingerprint(cycle["candidate"]) != cycle["candidate_sha256"] or
                    fingerprint(cycle["baseline"]) != cycle["baseline_sha256"]):
                raise ValueError("Frozen methodology fingerprint mismatch.")
            source = self.store.get("snapshots", cycle["holdout_snapshot_id"])
            if source["sha256"] != cycle["holdout_snapshot_sha256"]:
                raise ValueError("Frozen holdout snapshot fingerprint mismatch.")
            cases = reference_set(source["snapshot"], cycle["holdout_labels"])
            result = compare_holdout(cycle["baseline"], cycle["candidate"], cases,
                                     **cycle["policy"], scripted=cycle["scripted"])
            updated = self.store.update_cycle(cycle["id"], "frozen",
                {"status": result["status"], "holdout": result, "validated_at": now()})
            return public_cycle(updated)
        if route == "/api/cycle/adopt":
            cycle = self.store.get("cycles", data["cycle_id"])
            if cycle["status"] != "validated":
                raise ValueError("Only a validated candidate may be adopted through this action.")
            if cycle.get("adopted_plan_id"):
                raise ValueError("Candidate has already been adopted.")
            # Preserve the original revision and the evidence; no production writes.
            record = self.store.add_plan(cycle["candidate"], cycle["baseline_plan_id"])
            updated = self.store.update_cycle(cycle["id"], "validated",
                                              {"adopted_plan_id": record["id"]})
            return {"plan": record, "cycle": public_cycle(updated)}
        if route == "/api/review":
            return self.store.human_review(data["run_id"], data["observation_id"], data["check_id"],
                                           data["status"], data["reason"])
        raise ValueError("Unknown action.")


def serve(path, *, port=8765, model=None, open_browser=True, auto_discover=True,
          include_content=True, startup_ai=False, startup_days=30, startup_limit=100, otel_file=None, project_root=None, source_only=False):
    app = Workbench(WorkbenchStore(path), model, otel_file=otel_file, project_root=project_root,
                    source_only=source_only)
    app.startup_options = {"include_content": include_content, "semantic": startup_ai,
                           "days": startup_days, "limit": startup_limit}
    app.startup = {"status": "loading" if auto_discover else "disabled"}
    token = secrets.token_urlsafe(32)
    page = (Path(__file__).parent / "templates" / "workbench.html").read_text(encoding="utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            # No request bodies, credentials or trace content in access logs.
            pass

        def trusted(self, post=False):
            host = f"127.0.0.1:{self.server.server_port}"
            if self.headers.get("Host") != host:
                return False
            if post and self.headers.get("Origin") != "http://" + host:
                return False
            return True

        def reply(self, status, body, content_type="application/json; charset=utf-8"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(body)

        def send_json(self, status, data):
            self.reply(status, json.dumps(data, ensure_ascii=False, allow_nan=False).encode())

        def do_GET(self):
            if not self.trusted():
                self.send_json(403, {"error": "Invalid host."})
                return
            route = urlsplit(self.path).path
            if route == "/":
                self.reply(200, page.replace("__ALPHA_TOKEN__", token).encode(), "text/html; charset=utf-8")
                return
            if not hmac.compare_digest(self.headers.get("X-Alpha-Token", ""), token):
                self.send_json(403, {"error": "Missing workbench token."})
                return
            try:
                if route == "/api/index":
                    self.send_json(200, {**app.store.index(check_langfuse=not source_only), "startup": app.startup,
                                         "project": app.project, "source_only": source_only,
                                         "discovery_source": "otlp" if app.otel_file is not None else "langfuse"})
                    return
                parts = route.strip("/").split("/")
                if len(parts) == 3 and parts[0] == "api" and parts[1] in TABLES:
                    record = app.store.get(parts[1], parts[2])
                    self.send_json(200, public_cycle(record) if parts[1] == "cycles" else record)
                else:
                    self.send_json(404, {"error": "Unknown route."})
            except (ValueError, KeyError):
                self.send_json(404, {"error": "Record not found."})

        def do_POST(self):
            if not self.trusted(post=True) or not hmac.compare_digest(self.headers.get("X-Alpha-Token", ""), token):
                self.send_json(403, {"error": "Invalid origin or workbench token."})
                return
            if self.headers.get_content_type() != "application/json":
                self.send_json(415, {"error": "Use JSON."})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= MAX_REQUEST:
                    self.send_json(413, {"error": "Invalid or oversized request."})
                    return
                body = json.loads(self.rfile.read(length), parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Nonfinite JSON value.")))
                # Serialize writes and model runs to prevent conflicting revisions or
                # unbounded concurrent judge requests. Reads remain available.
                if not app.lock.acquire(blocking=False):
                    self.send_json(409, {"error": "Another action is running."})
                    return
                try:
                    result = app.action(urlsplit(self.path).path, body)
                finally:
                    app.lock.release()
                self.send_json(200, result)
            except (ValueError, KeyError, TypeError) as exc:
                self.send_json(400, {"error": str(exc)[:500] if isinstance(exc, ValueError) else "Missing or invalid request fields."})
            except Exception:
                self.send_json(500, {"error": "Action failed. Check the local configuration and model CLI."})

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"Alpha workbench: {url}\nLocal database: {path}")
    if auto_discover:
        threading.Thread(target=app.initialize, daemon=True, name="alpha-discovery").start()
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
