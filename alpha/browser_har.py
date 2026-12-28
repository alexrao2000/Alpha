"""Inspect a user-supplied browser network capture without making any requests.

Only explicit structured browser or computer-use markers count as evidence.
Unknown shapes remain discovery hints.
"""

from collections import Counter
from datetime import datetime, timezone
import base64
import binascii
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit


MAX_HAR_BYTES = 256 * 1024 * 1024
MAX_IMAGE_BYTES = 16 * 1024 * 1024
MAX_NODES = 250_000
ACTION_TYPES = {
    "computer_use_call", "computer_call", "browser_use_call", "browser_call",
    "browser_tool_call", "browser_action", "computer_action",
    "computer_use_call_output", "computer_call_output", "browser_call_output",
    "browser_tool_result", "browser_action_result",
}
SCREENSHOT_TYPES = {"computer_screenshot", "browser_screenshot", "screenshot", "input_image", "output_image", "image_asset_pointer"}
BROWSER_TOOLS = re.compile(
    r"^(?:computer(?:_use)?|browser_use|browser_control|mcp__cua_repl)(?:$|[._])"
    r"|^browser\.(?:click|scroll|type|navigate|goto|screenshot|snapshot|press|select|evaluate)$",
    re.IGNORECASE,
)
SCHEMA_HINT = re.compile(r"^[a-zA-Z0-9._-]{1,100}$")


def digest(value):
    return hashlib.sha256(value).hexdigest()


def json_bytes(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def object_or_empty(value):
    return value if isinstance(value, dict) else {}


def body(entry):
    content = object_or_empty(entry.get("response")).get("content", {})
    if not isinstance(content, dict) or not isinstance(content.get("text"), str):
        return None, ""
    mime = str(content.get("mimeType", "")).split(";", 1)[0].strip().lower()
    try:
        if content.get("encoding") == "base64":
            return base64.b64decode(content["text"], validate=True), mime
        if content.get("encoding") not in (None, ""):
            return None, mime
        return content["text"].encode("utf-8"), mime
    except (ValueError, UnicodeError):
        return None, mime


def image_extension(data):
    if len(data) > MAX_IMAGE_BYTES:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n") and data.endswith(b"IEND\xaeB\x60\x82"):
        return "png"
    if data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 16:
        return "webp"
    if data.startswith((b"GIF87a", b"GIF89a")) and data.endswith(b";"):
        return "gif"
    return None


def decode_json(text):
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, (dict, list)) else None


def sse_documents(text):
    fields = []
    for line in text.splitlines() + [""]:
        if not line:
            if fields:
                value = decode_json("\n".join(fields))
                if value is not None:
                    yield value
                fields = []
        elif line.startswith("data:"):
            fields.append(line[5:].removeprefix(" "))


def documents(entry, data, mime, counts):
    if data is not None and not mime.startswith("image/"):
        try:
            text = data.decode("utf-8-sig")
        except UnicodeError:
            text = ""
        if mime == "text/event-stream" or text.lstrip().startswith(("data:", "event:")):
            for index, value in enumerate(sse_documents(text)):
                counts["sse_documents"] += 1
                yield "sse", index, value
        elif mime in ("application/x-ndjson", "application/jsonl", "application/ndjson"):
            for index, line in enumerate(text.splitlines()):
                if (value := decode_json(line)) is not None:
                    counts["ndjson_documents"] += 1
                    yield "ndjson", index, value
        elif mime.endswith("json") or text.lstrip().startswith(("{", "[")):
            value = decode_json(text)
            if value is not None:
                counts["json_documents"] += 1
                yield "json", 0, value
            else:
                counts["invalid_json_bodies"] += 1
    frames = entry.get("_webSocketMessages", [])
    for index, frame in enumerate(frames if isinstance(frames, list) else []):
        if not isinstance(frame, dict) or frame.get("type") not in ("receive", "received"):
            continue
        if isinstance(frame.get("data"), str) and (value := decode_json(frame["data"])) is not None:
            counts["websocket_documents"] += 1
            yield "websocket", index, value


def pointer_part(key):
    return str(key).replace("~", "~0").replace("/", "~1")


def nodes(value, *, stop_at_browser=False):
    stack = [(value, "", {})]
    count = 0
    while stack:
        node, pointer, inherited = stack.pop()
        if not isinstance(node, (dict, list)):
            continue
        count += 1
        if count > MAX_NODES:
            raise ValueError("A response contains too many structured records. Use a smaller capture.")
        if isinstance(node, dict):
            context = dict(inherited)
            for key in ("session_id", "conversation_id", "turn_id"):
                if isinstance(node.get(key), str) and node[key]:
                    context[key] = node[key]
            yield node, pointer, context
            if stop_at_browser and classify(node):
                continue
            stack.extend((child, pointer + "/" + pointer_part(key), context)
                         for key, child in reversed(list(node.items()))
                         if isinstance(child, (dict, list)))
        else:
            stack.extend((child, pointer + "/" + str(index), inherited)
                         for index, child in reversed(list(enumerate(node)))
                         if isinstance(child, (dict, list)))


def marker(node):
    for key in ("type", "content_type", "kind", "event"):
        value = node.get(key)
        if isinstance(value, str):
            return value
    return ""


def web_browser_call(node):
    """Decode the structured tool envelope inside a web conversation message."""
    author = object_or_empty(node.get("author"))
    content = object_or_empty(node.get("content"))
    if (author.get("role") != "tool" or author.get("name") != "api_tool.call_tool"
            or content.get("content_type") != "code" or content.get("language") != "json"
            or not isinstance(content.get("text"), str)):
        return None
    call = decode_json(content["text"])
    if (isinstance(call, dict) and call.get("type") == "mcpToolCall"
            and call.get("server") == "cua_repl" and call.get("tool") == "js"
            and isinstance(call.get("id"), str) and call["id"]):
        return call
    return None


def web_screenshots(metadata):
    shots = metadata.get("flora_browser_screenshots")
    if isinstance(shots, list):
        for shot in shots:
            pointer = object_or_empty(object_or_empty(shot).get("image_asset_pointer"))
            ref = pointer.get("asset_pointer")
            if pointer.get("content_type") == "image_asset_pointer" and isinstance(ref, str) and ref:
                yield ref


def captured_download(entry, data, mime):
    """Link an asset pointer only through an exact download response in this HAR."""
    if data is None or not mime.endswith("json"):
        return None
    url = object_or_empty(entry.get("request")).get("url")
    if not isinstance(url, str):
        return None
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    match = re.fullmatch(r"/backend-api/files/download/(file_[a-zA-Z0-9_-]+)", path)
    if match:
        info = object_or_empty(decode_json(data))
        if isinstance(info.get("download_url"), str):
            return "sediment://" + match[1], info["download_url"]
    return None


def classify(node):
    kind = marker(node)
    if kind in ACTION_TYPES:
        return kind
    if kind in ("computer_screenshot", "browser_screenshot"):
        return kind
    author = node.get("author")
    author = author if isinstance(author, dict) else {}
    role = author.get("role", node.get("role"))
    tool = node.get("recipient") if role == "assistant" else author.get("name") if role == "tool" else None
    if isinstance(tool, str) and BROWSER_TOOLS.match(tool):
        return "browser_tool_message" if role == "assistant" else "browser_tool_result_message"
    return None


def first_value(node, keys):
    for key in keys:
        if node.get(key) is not None:
            return node[key]
    return None


def user_text(node):
    author = node.get("author")
    role = author.get("role") if isinstance(author, dict) else node.get("role")
    if role != "user":
        return None
    content = node.get("content")
    if isinstance(content, str):
        return content or None
    if isinstance(content, dict):
        content = content.get("parts", content.get("text"))
    if isinstance(content, str):
        return content or None
    if isinstance(content, list):
        texts = [part if isinstance(part, str) else part.get("text")
                 for part in content if isinstance(part, str) or isinstance(part, dict)]
        return "\n".join(text for text in texts if isinstance(text, str) and text) or None
    return None


def screenshot_references(value):
    if isinstance(value, str) and value.startswith("data:image/"):
        yield value
    if not isinstance(value, (dict, list)):
        return
    for node, _, _ in nodes(value):
        kind = marker(node)
        if kind in SCREENSHOT_TYPES:
            ref = first_value(node, ("image_url", "url", "asset_pointer", "file_id"))
            if isinstance(ref, dict):
                ref = ref.get("url")
            if isinstance(ref, str) and ref:
                yield ref
        screenshot = node.get("screenshot")
        if isinstance(screenshot, str) and screenshot:
            yield screenshot
        elif isinstance(screenshot, dict):
            ref = first_value(screenshot, ("image_url", "url", "asset_pointer", "file_id"))
            if isinstance(ref, dict):
                ref = ref.get("url")
            if isinstance(ref, str) and ref:
                yield ref


def artifact(reference, image_responses, assets, linked_entries):
    source = []
    data = None
    if reference.startswith("data:image/") and ";base64," in reference:
        try:
            encoded = reference.split(",", 1)[1]
            if len(encoded) <= (MAX_IMAGE_BYTES * 4 // 3 + 4):
                data = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            pass
    else:
        candidates = image_responses.get(reference, [])
        distinct = {digest(raw): raw for _, raw in candidates}
        if len(distinct) > 1:
            return {"status": "ambiguous", "reference_sha256": digest(reference.encode())}
        if distinct:
            data = next(iter(distinct.values()))
            source = [index for index, _ in candidates]
    extension = image_extension(data) if data is not None else None
    if extension is None:
        return {"status": "unavailable" if data is None else "invalid_image",
                "reference_sha256": digest(reference.encode())}
    sha = digest(data)
    assets[sha] = (extension, data)
    linked_entries.update(source)
    return {"status": "available", "sha256": sha, "format": extension, "bytes": len(data),
            "response_entries": source}


def timestamp_ns(value, milliseconds=False):
    try:
        if type(value) in (int, float):
            seconds = value / 1000 if milliseconds else value
            if not 0 < seconds < 10_000_000_000:
                return None
            return str(int(seconds * 1_000_000_000))
        if isinstance(value, str):
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                return None
            return timestamp_ns(stamp.astimezone(timezone.utc).timestamp())
    except (ValueError, OverflowError, OSError):
        pass
    return None


def trace_export(records, capture_sha):
    trace_id = capture_sha[:32]
    root = digest(("root:" + capture_sha).encode())[:16]
    spans = [{"traceId": trace_id, "spanId": root, "name": "Imported browser capture"}]
    grouped = {}
    for record in records:
        grouped.setdefault(record["activity_id"], []).append(record)
    for identity, observations in grouped.items():
        latest = observations[-1]
        span = {
            "traceId": trace_id, "spanId": digest(identity.encode())[:16], "parentSpanId": root,
            "name": latest["kind"],
        }
        if any(row["kind"] not in ("computer_screenshot", "browser_screenshot") for row in observations):
            span["attributes"] = [{"key": "gen_ai.operation.name", "value": {"stringValue": "execute_tool"}}]
        statuses = [row["status"] for row in observations if row["status"]]
        if statuses:
            last = statuses[-1]
            if last in ("failed", "error"):
                span["status"] = {"code": 2}
            elif last in ("completed", "success", "succeeded"):
                span["status"] = {"code": 1}
        starts = [row["start_time_ns"] for row in observations if row["start_time_ns"]]
        ends = [row["end_time_ns"] for row in observations if row["end_time_ns"]]
        if starts:
            span["startTimeUnixNano"] = min(starts, key=int)
        if ends:
            span["endTimeUnixNano"] = max(ends, key=int)
        if starts and ends and int(span["endTimeUnixNano"]) < int(span["startTimeUnixNano"]):
            span.pop("startTimeUnixNano")
            span.pop("endTimeUnixNano")
        spans.append(span)
    return {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}


def read_har(path: Path):
    if path.stat().st_size > MAX_HAR_BYTES:
        raise ValueError("HAR exceeds 256 MiB. Export a smaller filtered capture.")
    raw = path.read_bytes()
    capture_sha = digest(raw)
    try:
        entries = json.loads(raw)["log"]["entries"]
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError("Expected a HAR JSON file containing log.entries.") from None
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise ValueError("HAR entries must be an array of objects.")
    counts = Counter()
    image_responses = {}
    downloads = {}
    image_entries = set()
    assets = {}
    linked_entries = set()
    records = {}
    requests = []
    web_requests = {}
    hints = Counter()
    field_hints = Counter()
    for index, entry in enumerate(entries):
        data, mime = body(entry)
        if data is None:
            counts["missing_response_bodies"] += 1
        else:
            counts["response_bodies"] += 1
        url = object_or_empty(entry.get("request")).get("url")
        if data is not None and mime.startswith("image/") and image_extension(data) and isinstance(url, str):
            image_responses.setdefault(url, []).append((index, data))
            image_entries.add(index)
        elif link := captured_download(entry, data, mime):
            ref, download_url = link
            downloads.setdefault(ref, []).append((index, download_url))
    for ref, links in downloads.items():
        image_responses[ref] = [candidate for _, url in links for candidate in image_responses.get(url, [])]
    for index, entry in enumerate(entries):
        data, mime = body(entry)
        for carrier, frame, value in documents(entry, data, mime, counts):
            found = False
            doc_requests = []
            for node, pointer, context in nodes(value, stop_at_browser=True):
                call = web_browser_call(node)
                kind = "web_browser_tool_call" if call else classify(node)
                if kind is None:
                    hint = marker(node)
                    if SCHEMA_HINT.fullmatch(hint) and re.search("browser|computer", hint, re.I):
                        hints[hint] += 1
                    for field in node:
                        if field == "flora_browser_screenshots":
                            continue
                        if SCHEMA_HINT.fullmatch(field) and re.search("browser|computer", field, re.I):
                            field_hints[field] += 1
                    if text := user_text(node):
                        request = {"source": {"entry": index, "carrier": carrier, "frame": frame,
                                              "pointer": pointer}, "text": text}
                        exchange = object_or_empty(node.get("metadata")).get("turn_exchange_id")
                        if isinstance(exchange, str) and exchange:
                            request["event_time_ns"] = timestamp_ns(node.get("create_time"))
                            request["exchange_id"] = digest(exchange.encode())
                            web_requests.setdefault(digest(json_bytes([exchange, node.get("id"), text])), request)
                        else:
                            doc_requests.append(request)
                    continue
                if not call:
                    found = True
                fingerprint = digest(json_bytes(node))
                metadata = object_or_empty(node.get("metadata"))
                if call:
                    # Paginated responses may omit the enclosing conversation ID.
                    context = {}
                    raw_id = call["id"]
                else:
                    raw_id = first_value(node, ("call_id", "item_id", "id"))
                identity = digest(json_bytes([context, raw_id if isinstance(raw_id, str) and raw_id else fingerprint]))
                source = {"entry": index, "carrier": carrier, "frame": frame, "pointer": pointer}
                if request_time := timestamp_ns(entry.get("startedDateTime")):
                    source["request_started_at_ns"] = request_time
                key = (identity, fingerprint)
                if key in records:
                    records[key]["sources"].append(source)
                    counts["duplicate_observations"] += 1
                    continue
                role = node.get("author", {}).get("role") if isinstance(node.get("author"), dict) else node.get("role")
                arguments = first_value(node, ("arguments", "input", "action", "actions", "tool_input"))
                output = first_value(node, ("output", "result", "tool_response"))
                if kind == "browser_tool_message" and arguments is None and role == "assistant":
                    arguments = node.get("content")
                if kind == "browser_tool_result_message" and output is None:
                    output = node.get("content")
                if kind in ("computer_screenshot", "browser_screenshot"):
                    references = set(screenshot_references(node))
                else:
                    references = set(screenshot_references(output))
                    references.update(screenshot_references({"screenshot": node.get("screenshot")}))
                status = node.get("status")
                if call:
                    arguments = call.get("arguments")
                    output = call.get("result")
                    status = call.get("status")
                    references.update(web_screenshots(metadata))
                record = {
                    "activity_id": identity, "payload_sha256": fingerprint, "kind": kind,
                    "status": status if status in ("in_progress", "completed", "failed", "incomplete", "error", "success", "succeeded", "cancelled") else None,
                    "sources": [source], "has_arguments": arguments is not None, "has_output": output is not None,
                    "event_time_ns": timestamp_ns(node.get("timestamp_ms"), True) or timestamp_ns(node.get("timestamp")),
                    "start_time_ns": timestamp_ns(node.get("started_at_ms"), True) or timestamp_ns(node.get("started_at")),
                    "end_time_ns": timestamp_ns(node.get("completed_at_ms"), True) or timestamp_ns(node.get("completed_at")),
                    "screenshots": [artifact(ref, image_responses, assets, linked_entries) for ref in sorted(references)],
                }
                if call:
                    exchange = metadata.get("turn_exchange_id")
                    if isinstance(exchange, str) and exchange:
                        record["exchange_id"] = digest(exchange.encode())
                    record["event_time_ns"] = timestamp_ns(node.get("create_time"))
                    duration = call.get("durationMs")
                    if type(duration) is int and duration >= 0:
                        record["duration_ms"] = duration
                    for item, ref in zip(record["screenshots"], sorted(references)):
                        if ref in downloads:
                            item["download_entries"] = [i for i, _ in downloads[ref]]
                record["content"] = {"title": node.get("title"), "arguments": arguments, "output": output}
                records[key] = record
            if found:
                requests.extend(doc_requests)
    rows = list(records.values())
    exchanges = {row["exchange_id"] for row in rows if "exchange_id" in row}
    requests.extend(request for request in web_requests.values() if request["exchange_id"] in exchanges)
    if rows and all(row["kind"] == "web_browser_tool_call" and row["event_time_ns"] for row in rows):
        rows.sort(key=lambda row: int(row["event_time_ns"]))
    screenshot_results = [asset for row in rows for asset in row["screenshots"]]
    report = {
        "source": "browser_har", "capture_sha256": capture_sha, "entries": len(entries),
        **{key: counts[key] for key in ("response_bodies", "missing_response_bodies", "json_documents",
                                        "sse_documents", "ndjson_documents", "websocket_documents",
                                        "invalid_json_bodies", "duplicate_observations")},
        "recognized_records": len(rows), "logical_items": len({row["activity_id"] for row in rows}),
        "kinds": dict(Counter(row["kind"] for row in rows)),
        "statuses": dict(Counter(row["status"] for row in rows if row["status"])),
        "records_with_arguments": sum(row["has_arguments"] for row in rows),
        "records_with_outputs": sum(row["has_output"] for row in rows),
        "screenshot_references": len(screenshot_results),
        "distinct_available_images": len(assets),
        "unavailable_image_references": sum(item["status"] != "available" for item in screenshot_results),
        "unlinked_image_responses": len(image_entries - linked_entries),
        "unknown_browser_markers": dict(hints.most_common(50)),
        "unknown_browser_fields": dict(field_hints.most_common(50)),
        "user_request_records": len(requests),
        "linked_exchanges": len(exchanges),
        "coverage": "recognized_browser_records" if rows else "no_recognized_browser_records",
        "evaluation_status": "requires independent expected outcomes",
    }
    return report, rows, requests, assets


def import_har(path: Path, out: Path, *, include_content=False):
    if out.exists():
        raise ValueError("Choose a new output directory.")
    report, rows, requests, assets = read_har(path)
    report["content_included"] = include_content
    if not include_content:
        for row in rows:
            del row["content"]
    capture_sha = report["capture_sha256"]
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    if include_content:
        images = out / "screenshots"
        images.mkdir(mode=0o700)
        for sha, (extension, data) in assets.items():
            (images / f"{sha}.{extension}").write_bytes(data)
        for row in rows:
            for item in row["screenshots"]:
                if item["status"] == "available":
                    item["file"] = f"screenshots/{item['sha256']}.{item['format']}"
        (out / "user-requests.jsonl").write_text(
            "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in requests), encoding="utf-8")
    (out / "browser-records.jsonl").write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    (out / "traces.otlp.json").write_text(json.dumps(trace_export(rows, capture_sha), indent=2) + "\n", encoding="utf-8")
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report
