"""Collect completed local Codex browser turns into a private, deduplicated queue."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from .contracts import ROOT
from .session import atomic_write

BROWSER_RE = re.compile(
    r"cua\.(?:getBrowser|getTab|createBrowserTab|listTabs|createBrowser)|agent\.browsers|"
    r"\b(?:browser|playwright)\.|BrowserTab",
    re.IGNORECASE,
)


def parse_date(value):
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc)
    if not isinstance(value, str):
        raise ValueError("Missing timestamp in completed turn.")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def is_cua_call(payload):
    namespace = payload.get("namespace") or ""
    name = payload.get("name") or ""
    return payload.get("type") in ("function_call", "custom_tool_call") and (
        namespace in ("mcp__cua_repl", "cua_repl") or name.startswith("mcp__cua_repl__")
    )


def browser_call(call):
    arguments = call.get("arguments")
    code = arguments.get("code", "") if isinstance(arguments, dict) else arguments
    return isinstance(code, str) and bool(BROWSER_RE.search(code))


def text_content(items):
    if not isinstance(items, list):
        return []
    return [item.get("text", "") for item in items if isinstance(item, dict)
            and item.get("type") in ("input_text", "output_text", "text")
            and isinstance(item.get("text"), str)]


def read_turns(path):
    session_id = None
    active = None
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            try:
                event = json.loads(line)
            except (json.JSONDecodeError, UnicodeError):
                continue  # A writer may still be appending its final line.
            if not isinstance(event, dict):
                continue
            payload = event.get("payload", {})
            if not isinstance(payload, dict):
                continue
            kind = event.get("type")
            item_type = payload.get("type")
            if kind == "session_meta":
                active = None
                session_id = payload.get("id") or payload.get("session_id")
            elif kind == "event_msg" and item_type == "task_started":
                active = {"session_id": session_id, "turn_id": payload.get("turn_id"),
                          "started_at": payload.get("started_at") or event.get("timestamp"),
                          "user_messages": [], "calls": {}, "assistant_summary": None}
            elif active is None:
                continue
            elif kind == "response_item" and item_type == "message" and payload.get("role") == "user":
                active["user_messages"].extend(text_content(payload.get("content")))
            elif kind == "response_item" and is_cua_call(payload):
                identifier = payload.get("call_id") or payload.get("id")
                if isinstance(identifier, str) and identifier:
                    arguments = payload.get("arguments", payload.get("input"))
                    if isinstance(arguments, str):
                        try:
                            arguments = json.loads(arguments)
                        except json.JSONDecodeError:
                            pass
                    active["calls"][identifier] = {
                        "call_id": identifier, "tool": payload.get("name"),
                        "arguments": arguments, "recorded_at": event.get("timestamp"),
                    }
            elif kind == "response_item" and item_type in ("function_call_output", "custom_tool_call_output"):
                call = active["calls"].get(payload.get("call_id"))
                if call is not None and "output" in payload:
                    call["output"] = payload.get("output")
                    call["output_at"] = event.get("timestamp")
            elif kind == "event_msg" and item_type == "item_completed":
                item = payload.get("item", {})
                call = active["calls"].get(item.get("id")) if isinstance(item, dict) else None
                if call is not None:
                    call.update({"status": item.get("status"), "started_at_ms": payload.get("started_at_ms"),
                                 "completed_at_ms": payload.get("completed_at_ms"), "duration": item.get("duration")})
            elif kind == "event_msg" and item_type == "task_complete":
                if payload.get("turn_id") != active["turn_id"]:
                    active = None
                    continue
                active["completed_at"] = event.get("timestamp") or payload.get("completed_at")
                active["assistant_summary"] = payload.get("last_agent_message")
                calls = list(active["calls"].values())
                if (active["session_id"] and active["turn_id"] and active["completed_at"]
                        and any(browser_call(call) for call in calls)):
                    active["calls"] = calls
                    active["source_transcript"] = str(path)
                    yield active
                active = None


def summarize(turn):
    calls = turn["calls"]
    outputs = [call["output"] for call in calls if call.get("output") is not None]
    images = sum(
        item.get("type") in ("input_image", "output_image")
        for output in outputs if isinstance(output, list)
        for item in output if isinstance(item, dict)
    )
    return {"capture_id": turn["capture_id"], "completed_at": turn["completed_at"],
            "calls": len(calls), "outputs": len(outputs), "images": images,
            "failed_calls": sum(call.get("status") == "failed" for call in calls)}


def default_sessions():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"


def setup(root, sessions):
    if not sessions.is_dir():
        raise ValueError("Local sessions directory not found. Supply --sessions-dir on the computer that ran the tasks.")
    sessions = sessions.resolve()
    if root.resolve().is_relative_to(sessions):
        raise ValueError("Choose a data directory outside the sessions directory.")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    settings = root / "settings.json"
    config = {"sessions_dir": str(sessions)}
    with lock(root):
        if settings.exists() and load(settings) != config:
            raise ValueError("This directory already uses a different session source. Choose another --data-dir.")
        if not settings.exists():
            atomic_write(settings, config)
    return {"data_dir": str(root.resolve()), "sessions_dir": str(sessions),
            "guide": str(ROOT / "docs" / "desktop-browser-setup.md"),
            "next": "Run alpha desktop-browser collect or use the guide to set up a local schedule."}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


@contextmanager
def lock(root):
    # A single lock protects both ingestion and decisions, including retries.
    with (root / ".collector.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def collect(root, sessions, now):
    if not sessions.is_dir():
        raise ValueError("The configured local sessions directory is unavailable.")
    state_path = root / "state.json"
    state = load(state_path) if state_path.exists() else {}
    cutoff = parse_date(state["last_scan_started"]) - timedelta(minutes=5) if state else now - timedelta(days=7)
    stamps = state.get("file_stamps", {})
    captures = root / "captures"
    captures.mkdir(mode=0o700, exist_ok=True)
    new = []
    scanned = 0
    for path in sorted(sessions.rglob("rollout-*.jsonl")):
        if path.is_symlink() or not path.is_file():
            continue
        stat = path.stat()
        stamp = [stat.st_size, stat.st_mtime_ns]
        if datetime.fromtimestamp(stat.st_mtime, timezone.utc) < cutoff or stamps.get(str(path)) == stamp:
            continue
        scanned += 1
        for turn in read_turns(path):
            if parse_date(turn["completed_at"]) < cutoff:
                continue
            identity = [turn["turn_id"], *[call["call_id"] for call in turn["calls"]]]
            key = sha256(json.dumps(identity).encode()).hexdigest()[:24]
            destination = captures / (key + ".json")
            if destination.exists() or (root / "decisions" / destination.name).exists():
                continue
            turn["capture_id"] = key
            atomic_write(destination, turn)
            new.append(summarize(turn))
        # Keep the pre-read stamp so concurrent appends are seen next time.
        stamps[str(path)] = stamp
    atomic_write(state_path, {"last_scan_started": now.isoformat(), "file_stamps": stamps})
    return {"scanned_files": scanned, "new_captures": new, "new_browser_calls": sum(t["calls"] for t in new)}


def pending(root):
    return [summarize(load(path)) for path in sorted((root / "captures").glob("*.json"))
            if not (root / "decisions" / path.name).exists()]


def run(root, command, decision=None):
    if not (root / "settings.json").is_file():
        raise ValueError("Run alpha setup --desktop-browser first.")
    with lock(root):
        if command == "collect":
            return collect(root, Path(load(root / "settings.json")["sessions_dir"]), datetime.now(timezone.utc))
        if command == "pending":
            return pending(root)
        from .desktop_cases import update
        return update(root, command, decision)
