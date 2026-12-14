"""Run authored contract checks against an explicitly selected local application."""
from http.cookiejar import CookieJar
import json
import re
from pathlib import Path
from time import perf_counter
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener

from .langfuse_source import NoRedirect
from .methodologies import MISSING, field


def evaluate_http(origin, cases):
    url = urlsplit(origin)
    if (url.scheme != "http" or url.hostname != "127.0.0.1" or url.port is None
            or url.username or url.password or url.path not in ("", "/") or url.query or url.fragment):
        raise ValueError("Use an explicit http://127.0.0.1:PORT origin for a disposable test app.")
    if not isinstance(cases, list) or not 1 <= len(cases) <= 100:
        raise ValueError("Supply 1 to 100 local HTTP scenarios.")
    seen = set()
    for case in cases:
        key = case.get("id") if isinstance(case, dict) else None
        steps = case.get("steps") if isinstance(case, dict) else None
        if (not isinstance(key, str) or not key or key in seen
                or not isinstance(steps, list) or not 1 <= len(steps) <= 15):
            raise ValueError("Each scenario needs a unique ID and 1 to 15 steps.")
        seen.add(key)
        for step in steps:
            if (not isinstance(step, dict) or step.get("method") not in ("GET", "POST", "PUT", "PATCH", "DELETE")
                    or not isinstance(step.get("path"), str)
                    or not re.fullmatch(r"/[A-Za-z0-9_./?=%&+-]*", step["path"]) or step["path"].startswith("//")):
                raise ValueError("An HTTP step needs a method and relative application path.")
            checks = step.get("equals", {})
            if (type(step.get("status")) is not int or not 100 <= step["status"] <= 599 or
                    not isinstance(checks, dict) or any(not isinstance(key, str) for key in checks)):
                raise ValueError("An HTTP step needs an expected status and optional field assertions.")

    results = []
    for case in cases:
        opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPCookieProcessor(CookieJar()))
        outcomes = []
        for index, step in enumerate(case["steps"], 1):
            body = json.dumps(step["body"]).encode() if "body" in step else None
            request = Request(origin.rstrip("/") + step["path"], method=step["method"], data=body,
                              headers={"Content-Type": "application/json"})
            start = perf_counter()
            try:
                try:
                    response = opener.open(request, timeout=10)
                except HTTPError as http_error:
                    response = http_error
                with response:
                    response_bytes = response.read(2 * 1024 * 1024 + 1)
                    if len(response_bytes) > 2 * 1024 * 1024:
                        raise ValueError("HTTP response exceeded the test limit.")
                    expected = step.get("equals", {})
                    data = json.loads(response_bytes) if expected else None
                    fields = {}
                    for path, value in expected.items():
                        observed = field(data, path)
                        fields[path] = observed is not MISSING and json.dumps(observed, sort_keys=True) == json.dumps(
                            value, sort_keys=True)
                    result = {"status": response.code, "fields": fields,
                              "passed": response.code == step["status"] and all(fields.values())}
            except (URLError, ValueError, TimeoutError, RecursionError):
                result = {"error": "Could not read the expected HTTP response.", "passed": False}
            outcomes.append({"step": index, **result, "duration_ms": round((perf_counter() - start) * 1000, 3)})
            if not result["passed"]:
                break
        results.append({"id": case["id"], "passed": all(step["passed"] for step in outcomes), "steps": outcomes})
    return {"cases": results, "passed": sum(case["passed"] for case in results), "total": len(results)}


def load(path):
    with Path(path).open("rb") as source:
        content = source.read(1024 * 1024 + 1)
    if len(content) > 1024 * 1024:
        raise ValueError("The HTTP scenario file exceeds 1 MiB.")
    return json.loads(content)
