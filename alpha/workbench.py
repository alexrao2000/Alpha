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
from .backends import CodexBackend
from .methodologies import (fingerprint, inventory, now, record_human,
                            run_methodology, starter_plan, suggest_plan,
                            validate_plan, validate_snapshot)

MAX_REQUEST = 30 * 1024 * 1024
TABLES = ("snapshots", "plans", "runs")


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

    def index(self):
        snapshots = [{k: v for k, v in s.items() if k != "snapshot"} |
                     {"source": s["snapshot"]["source"], "truncated": s["snapshot"]["truncated"],
                      "content_included": s["snapshot"]["content_included"]}
                     for s in self.list("snapshots")]
        plans = self.list("plans")
        runs = [{k: v for k, v in r.items() if k not in ("results", "methodology", "judge_usage")}
                for r in self.list("runs")]
        return {"snapshots": snapshots, "plans": plans, "runs": runs, "langfuse_configured": lf.configured()}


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
    def __init__(self, store, model=None):
        self.store, self.model = store, model
        self.lock = threading.Lock()

    def action(self, route, data):
        if not isinstance(data, dict):
            raise ValueError("Request must be a JSON object.")
        if route == "/api/snapshot/demo":
            return self.store.add_snapshot(sample_snapshot(), "Synthetic demo")
        if route == "/api/snapshot/import":
            return self.store.add_snapshot(data["snapshot"], data.get("title", "Imported observations"))
        if route == "/api/snapshot/langfuse":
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
        if route == "/api/review":
            return self.store.human_review(data["run_id"], data["observation_id"], data["check_id"],
                                           data["status"], data["reason"])
        raise ValueError("Unknown action.")


def serve(path, *, port=8765, model=None, open_browser=True):
    app = Workbench(WorkbenchStore(path), model)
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
                    self.send_json(200, app.store.index())
                    return
                parts = route.strip("/").split("/")
                if len(parts) == 3 and parts[0] == "api" and parts[1] in TABLES:
                    self.send_json(200, app.store.get(parts[1], parts[2]))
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
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
