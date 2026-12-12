"""Read existing Langfuse observations. Credentials never enter snapshots."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler


MAX_ROWS = 500
MAX_PAGES = 30
MAX_RESPONSE = 20 * 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def connection_settings():
    host = (os.getenv("LANGFUSE_HOST") or os.getenv("LANGFUSE_BASE_URL") or
            "https://cloud.langfuse.com").rstrip("/")
    parsed = urlsplit(host)
    if (parsed.scheme not in ("https", "http") or not parsed.hostname or parsed.username or
            parsed.password or parsed.query or parsed.fragment or parsed.path):
        raise ValueError("LANGFUSE_HOST must be an HTTP(S) origin without credentials or path.")
    if parsed.scheme == "http" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Use HTTPS for non-loopback Langfuse hosts.")
    public, secret = os.getenv("LANGFUSE_PUBLIC_KEY"), os.getenv("LANGFUSE_SECRET_KEY")
    if not public or not secret:
        raise ValueError("Set LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY before starting Alpha.")
    return host, public, secret


def configured():
    return bool(os.getenv("LANGFUSE_PUBLIC_KEY") and os.getenv("LANGFUSE_SECRET_KEY"))


def get_page(path, params):
    host, public, secret = connection_settings()
    if path not in ("/api/public/v2/observations", "/api/public/observations"):
        raise ValueError("Unsupported Langfuse endpoint.")
    auth = base64.b64encode(f"{public}:{secret}".encode()).decode()
    req = Request(host + path + "?" + urlencode(params), headers={
        "Authorization": "Basic " + auth, "Accept": "application/json"})
    try:
        with build_opener(NoRedirect()).open(req, timeout=20) as response:
            data = response.read(MAX_RESPONSE + 1)
    except HTTPError as exc:
        raise ValueError(f"Langfuse returned HTTP {exc.code}; check credentials, version and filters.") from None
    except (URLError, TimeoutError):
        raise ValueError("Could not reach the configured Langfuse instance.") from None
    if len(data) > MAX_RESPONSE:
        raise ValueError("Langfuse page exceeded the response limit; narrow the query.")
    try:
        result = json.loads(data)
    except ValueError:
        raise ValueError("Langfuse returned invalid JSON.") from None
    if not isinstance(result, dict) or not isinstance(result.get("data"), list) or not isinstance(result.get("meta"), dict):
        raise ValueError("Unexpected Langfuse response structure.")
    return result


def decode_io(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def normalize(row, *, include_content=False):
    if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
        raise ValueError("Observation has no stable ID.")
    keys = ("id", "traceId", "name", "type", "level", "startTime", "endTime",
            "parentObservationId", "isRootObservation", "latency", "totalUsage",
            "inputUsage", "outputUsage", "totalCost", "model", "traceName",
            "version", "environment", "sessionId")
    out = {key: row[key] for key in keys if key in row}
    if out.get("latency") is None and row.get("startTime") and row.get("endTime"):
        try:
            start = datetime.fromisoformat(row["startTime"].replace("Z", "+00:00"))
            end = datetime.fromisoformat(row["endTime"].replace("Z", "+00:00"))
            out["latency"] = max(0, (end - start).total_seconds())
        except (ValueError, TypeError, AttributeError):
            pass
    # Older observation responses can expose usage under a nested object.
    usage = row.get("usage")
    if isinstance(usage, dict):
        for target, source in (("totalUsage", "total"), ("inputUsage", "input"), ("outputUsage", "output")):
            if out.get(target) is None and usage.get(source) is not None:
                out[target] = usage[source]
    if include_content:
        for key in ("input", "output", "metadata"):
            if key in row:
                out[key] = decode_io(row[key])
    return out


def import_observations(*, days=7, limit=100, name="", observation_type="",
                        include_content=False, api_version="v2", fetch=get_page,
                        now=None):
    if type(days) is not int or not 1 <= days <= 90:
        raise ValueError("Choose a lookback between 1 and 90 days.")
    if type(limit) is not int or not 1 <= limit <= MAX_ROWS:
        raise ValueError(f"Choose a row limit between 1 and {MAX_ROWS}.")
    if api_version not in ("v1", "v2"):
        raise ValueError("Choose v2 for current Langfuse or v1 for older self-hosted versions.")
    if type(include_content) is not bool or not isinstance(name, str) or not isinstance(observation_type, str):
        raise ValueError("Invalid import filters.")
    end = now or datetime.now(timezone.utc)
    start = end - timedelta(days=days)
    params = {"fromStartTime": start.isoformat(), "toStartTime": end.isoformat()}
    if name:
        params["name"] = name
    if observation_type:
        params["type"] = observation_type
    if api_version == "v2":
        params["fields"] = "core,basic,usage,metrics,model,trace_context" + (",io,metadata" if include_content else "")
    endpoint = "/api/public/v2/observations" if api_version == "v2" else "/api/public/observations"
    rows, ids, cursors = [], set(), set()
    cursor, page, more = None, 1, True
    for _ in range(MAX_PAGES):
        query = {**params, "limit": min(100, limit - len(rows))}
        if api_version == "v2":
            if cursor:
                query["cursor"] = cursor
        else:
            query["page"] = page
        response = fetch(endpoint, query)
        for raw in response["data"]:
            item = normalize(raw, include_content=include_content)
            if item["id"] not in ids:
                ids.add(item["id"])
                rows.append(item)
            if len(rows) == limit:
                break
        meta = response["meta"]
        if api_version == "v2":
            cursor = meta.get("cursor")
            more = bool(cursor)
            if cursor:
                if cursor in cursors:
                    raise ValueError("Langfuse repeated a pagination cursor.")
                cursors.add(cursor)
        else:
            total_pages = meta.get("totalPages")
            more = page < total_pages if isinstance(total_pages, int) else len(response["data"]) >= query["limit"]
            page += 1
        if not more or len(rows) >= limit:
            break
    return {"source": "langfuse", "api_version": api_version, "scope": params,
            "content_included": include_content, "truncated": more,
            "rows": rows}
