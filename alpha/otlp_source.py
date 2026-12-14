"""Read metadata from local OTLP/HTTP JSON trace export requests."""
from collections import OrderedDict
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from .methodologies import MAX_ROWS


MAX_FILE_BYTES = 20 * 1024 * 1024
TRACE_ID = re.compile(r"[0-9a-fA-F]{32}")
SPAN_ID = re.compile(r"[0-9a-fA-F]{16}")
TOKEN_FIELDS = {
    "gen_ai.usage.input_tokens": "inputUsage",
    "gen_ai.usage.output_tokens": "outputUsage",
}
MODEL_FIELDS = ("gen_ai.response.model", "gen_ai.request.model")


def export_requests(data):
    try:
        yield json.loads(data)
    except (UnicodeError, RecursionError):
        raise ValueError("Invalid OTLP JSON trace file.") from None
    except json.JSONDecodeError:
        for line_no, line in enumerate(data.split(b"\n"), 1):
            if line.strip():
                try:
                    yield json.loads(line)
                except (ValueError, UnicodeError, RecursionError):
                    raise ValueError(f"Invalid OTLP JSON on line {line_no}.") from None


def children(parent, key, *, required=False):
    items = parent.get(key, None if required else []) if isinstance(parent, dict) else None
    if not isinstance(items, list):
        raise ValueError(f"Invalid OTLP trace export: expected a {key} array.")
    return items


def hex_id(value, pattern):
    if isinstance(value, str) and pattern.fullmatch(value) and int(value, 16):
        return value.lower()
    raise ValueError("OTLP spans require nonzero hexadecimal trace and span IDs.")


def unsigned(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
        value = int(value)
    return value if type(value) is int and 0 <= value < 2**64 else None


def timestamp(nanos):
    seconds, fraction = divmod(nanos, 10**9)
    base = datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    return f"{base}.{fraction:09d}Z"


def label(value):
    if isinstance(value, str) and 0 < len(value.strip()) <= 500:
        return value.strip()
    return None


def observation(span):
    if not isinstance(span, dict):
        raise ValueError("Invalid OTLP span.")
    trace_id = hex_id(span.get("traceId"), TRACE_ID)
    span_id = hex_id(span.get("spanId"), SPAN_ID)
    parent = span.get("parentSpanId")
    status = span.get("status")
    row = {"id": f"{trace_id}:{span_id}", "traceId": trace_id,
           "isRootObservation": parent in (None, ""),
           "level": "ERROR" if isinstance(status, dict) and status.get("code") == 2 else "DEFAULT"}
    if not row["isRootObservation"]:
        row["parentObservationId"] = f"{trace_id}:{hex_id(parent, SPAN_ID)}"
    if name := label(span.get("name")):
        row["name"] = name
    start, end = unsigned(span.get("startTimeUnixNano")), unsigned(span.get("endTimeUnixNano"))
    if start is not None:
        row["startTime"] = timestamp(start)
    if end is not None:
        row["endTime"] = timestamp(end)
    if start is not None and end is not None and end >= start:
        row["latency"] = (end - start) / 10**9

    attributes = {}
    for attribute in children(span, "attributes"):
        if not isinstance(attribute, dict) or not isinstance(attribute.get("value"), dict):
            continue
        key = attribute.get("key")
        if not isinstance(key, str):
            continue
        if key in (*MODEL_FIELDS, "gen_ai.operation.name"):
            attributes[key] = label(attribute["value"].get("stringValue"))
        elif key in TOKEN_FIELDS:
            if (count := unsigned(attribute["value"].get("intValue"))) is not None:
                row[TOKEN_FIELDS[key]] = count
    model = next((attributes[key] for key in MODEL_FIELDS if attributes.get(key)), None)
    operation = attributes.get("gen_ai.operation.name")
    if model:
        row["model"] = model
    if "inputUsage" in row and "outputUsage" in row:
        row["totalUsage"] = row["inputUsage"] + row["outputUsage"]
    if operation == "execute_tool":
        row["type"] = "TOOL"
    elif model or operation in ("chat", "generate_content", "text_completion", "embeddings"):
        row["type"] = "GENERATION"
    else:
        row["type"] = "SPAN"
    return row


def import_traces(path, *, limit=100):
    if type(limit) is not int or not 1 <= limit <= MAX_ROWS:
        raise ValueError(f"Choose a span limit between 1 and {MAX_ROWS}.")
    path = Path(path)
    try:
        if not path.is_file():
            raise OSError
        with path.open("rb") as source:
            data = source.read(MAX_FILE_BYTES + 1)
    except OSError:
        raise ValueError("Could not read the OTLP trace file. Check the path and permissions.") from None
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("OTLP trace file exceeds 20 MiB. Import a smaller export.")
    rows = OrderedDict()
    truncated = False
    if data.strip():
        for request in export_requests(data):
            for resource in children(request, "resourceSpans", required=True):
                for scope in children(resource, "scopeSpans"):
                    for span in children(scope, "spans"):
                        row = observation(span)
                        rows[row["id"]] = row
                        rows.move_to_end(row["id"])
                        if len(rows) > limit:
                            rows.popitem(last=False)
                            truncated = True
    return {"source": "otlp", "scope": {"limit": limit}, "content_included": False,
            "truncated": truncated, "rows": list(rows.values())}
