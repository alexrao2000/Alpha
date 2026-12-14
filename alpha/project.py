"""Inspect an application without importing or running its source."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from . import langfuse_source
from .modalities import ModalityDiscovery


EXCLUDED = {"node_modules", "vendor", "dist", "build", "coverage", "__pycache__", "integrations"}
SOURCE_SUFFIXES = {".js", ".jsx", ".ts", ".tsx", ".py"}
TEST_FILE = re.compile(r"(?:test_.*\.py|.*_test\.py|.*\.(?:test|spec)\.[cm]?[jt]sx?)$")
NODE_TEST = re.compile(r"""^\s*(?:test|it)\(\s*(['"])([^\r\n]{1,180}?)\1\s*,""", re.M)
HTTP_ROUTE = re.compile(
    r"""req(?:uest)?\.method\s*===\s*["'](GET|POST|PUT|PATCH|DELETE)["']\s*&&\s*"""
    r"""path\s*===\s*["'](/[\w/-]+)["']"""
)
FRAMEWORK_ROUTE = re.compile(
    r"""(?:app|router)\.(get|post|put|patch|delete)\(\s*["'](/[\w/-]+)["']""",
    re.I,
)
TEST_METHODS = (
    ("State verification", r"\b(?:approv\w*|confirm\w*|remember\w*|memory|persist\w*|undo|rollback)\b"),
    ("Multi-turn replay", r"\b(?:follow.up|previous|context|prior|multi.turn|conversation)\b"),
    ("Fault recovery", r"\b(?:failure|failed|fallback|recover|unavailable|retry|timeout)\b"),
    ("Performance", r"\b(?:latency|call budget|model calls?|spend|concurrent|tokens?)\b"),
    ("Deterministic assertions", r"\b(?:revenue|accuracy|amount|total|compar\w*|count|sort|bound|sampl\w*|rank\w*)\b"),
)


def read_source(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1024 * 1024:
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def files(root):
    count = 0
    for directory, folders, names in os.walk(root):
        folders[:] = sorted(name for name in folders if not name.startswith(".") and name not in EXCLUDED)
        for name in sorted(names):
            path = Path(directory) / name
            if not name.startswith(".") and (path.suffix in SOURCE_SUFFIXES or TEST_FILE.fullmatch(name)):
                count += 1
                if count > 400:
                    return
                yield path


def test_cases(path, source):
    if not TEST_FILE.fullmatch(path.name):
        return []
    if path.suffix == ".py":
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return []
        return [(item.name, item.lineno) for item in ast.walk(tree)
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_")]
    return [(match[2], source.count("\n", 0, match.start(2)) + 1) for match in NODE_TEST.finditer(source)]


def dependency_names(root):
    dependencies = set()
    try:
        package = json.loads(read_source(root / "package.json"))
        for group in ("dependencies", "devDependencies", "optionalDependencies"):
            if isinstance(package.get(group), dict):
                dependencies.update(package[group])
    except (OSError, ValueError, AttributeError):
        pass
    for name in ("pyproject.toml", "requirements.txt"):
        try:
            content = read_source(root / name)
        except OSError:
            continue
        dependencies.update(name.lower() for name in re.findall(
            r"\b(?:langfuse|openai|anthropic|opentelemetry-[\w-]+|pillow|opencv-python|pydub|librosa|soundfile|torchaudio|moviepy|ffmpeg-python|selenium|playwright|pydantic|jsonschema|psycopg|sqlalchemy)\b",
            content, re.I))
    return dependencies


def local_trace_file(root):
    candidates = sorted(root.glob(".data/*.traces.jsonl"))
    return candidates[0] if len(candidates) == 1 and candidates[0].is_file() else None


def contract_cases(root):
    """Generate read-only checks supported by explicit OpenAPI contracts."""
    files = (root / "openapi.json", root / "docs" / "openapi.json")
    for path in files:
        try:
            document = json.loads(read_source(path))
        except (ValueError, OSError):
            continue
        if isinstance(document, dict) and isinstance(document.get("paths"), dict):
            break
    else:
        return []
    cases = []
    for route, methods in document["paths"].items():
        if not re.fullmatch(r"/[A-Za-z0-9_./-]*", route) or route.startswith("//") or not isinstance(methods, dict):
            continue
        operation = methods.get("get")
        if not isinstance(operation, dict) or operation.get("security", document.get("security")):
            continue
        if methods.get("parameters") or operation.get("parameters") or operation.get("requestBody"):
            continue
        responses = operation.get("responses")
        if not isinstance(responses, dict):
            continue
        successful = [key for key in responses if re.fullmatch(r"2[0-9]{2}", key)]
        if len(successful) != 1 or not isinstance(responses[successful[0]], dict):
            continue
        status = successful[0]
        response = responses[status]
        content = response.get("content", {})
        media = content.get("application/json", {}) if isinstance(content, dict) else {}
        schema = media.get("schema", {}) if isinstance(media, dict) else {}
        properties = schema.get("properties", {}) if isinstance(schema, dict) else {}
        required = schema.get("required", []) if isinstance(schema, dict) else []
        checks = {key: properties[key]["const"] for key in required
                  if isinstance(key, str) and re.fullmatch(r"[\w-]+", key)
                  and isinstance(properties.get(key), dict) and "const" in properties[key]} if (
                      isinstance(properties, dict) and isinstance(required, list)) else {}
        cases.append({"id": "GET " + route, "steps": [
            {"method": "GET", "path": route, "status": int(status), "equals": checks},
        ]})
        if len(cases) >= 100:
            break
    return cases


def inspect_project(root, *, otel_file=None, source_only=False):
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError("Choose an existing project directory.")
    dependencies = dependency_names(root)
    langfuse = not source_only and langfuse_source.configured(root)
    local_file = None if source_only else local_trace_file(root)
    telemetry = "otlp" if otel_file else "langfuse" if langfuse else "otlp" if local_file else "source"
    otel_installed = any(name.startswith(("@opentelemetry/", "opentelemetry-")) for name in dependencies)
    if langfuse:
        instrumentation = "Use the configured Langfuse project."
    elif otel_installed or otel_file or local_file:
        instrumentation = "Reuse OpenTelemetry. Send OTLP JSON traces to a local Alpha receiver if you need live ingestion."
    elif "langfuse" in dependencies:
        instrumentation = "Configure the existing Langfuse integration if remote trace collection is approved."
    elif dependencies & {"openai", "anthropic"}:
        instrumentation = "Use a reviewed SDK instrumentation change if you need model traces. Check the provider, destination, and fields before deploying."
    else:
        instrumentation = "Start with local tests. Instrument the relevant runtime operations if you need measured model or tool activity."

    cases, endpoints = [], {}
    modalities = ModalityDiscovery(dependencies)
    for path in files(root):
        try:
            source = read_source(path)
        except OSError:
            continue
        relpath = path.relative_to(root).as_posix()
        modalities.observe_source(relpath, source, is_test=bool(TEST_FILE.fullmatch(path.name)))
        for title, line in test_cases(path, source):
            method = next((label for label, pattern in TEST_METHODS if re.search(pattern, title, re.I)),
                          "Native tests")
            cases.append({"file": relpath, "line": line, "name": title, "method": method})
        if not TEST_FILE.fullmatch(path.name):
            for pattern in (HTTP_ROUTE, FRAMEWORK_ROUTE):
                for match in pattern.finditer(source):
                    verb, endpoint = match[1].upper(), match[2]
                    endpoints.setdefault((verb, endpoint), {"method": verb, "path": endpoint, "file": relpath})
    suites = {}
    for case in cases[:500]:
        suite = suites.setdefault(case["method"], [])
        if len(suite) < 3:
            suite.append(case)
    return {"source": telemetry, "instrumentation": instrumentation, "suites": suites,
            "contract_cases": contract_cases(root), "modality_profile": modalities.report(),
            "test_count": len(cases), "cases": cases[:500], "endpoints": list(endpoints.values())[:100]}


def check_project(root, file, name=None, *, timeout=120):
    root = Path(root).resolve()
    path = (root / file).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("Choose a test file inside the project.")
    relative = path.relative_to(root)
    cases = test_cases(path, read_source(path))
    if not cases or name and name not in {title for title, _ in cases}:
        raise ValueError("Select a test found by alpha init.")
    if path.suffix == ".py":
        if name:
            raise ValueError("Run Python unittest files as a group. Omit --name.")
        command = [sys.executable, "-m", "unittest", "discover", "-s", str(relative.parent), "-p", path.name]
    else:
        command = ["node", "--test", "--test-reporter=tap"]
        if name:
            command.append("--test-name-pattern=^" + re.escape(name) + "$")
        command.append("./" + relative.as_posix())
    started = perf_counter()
    with TemporaryDirectory(prefix="alpha-check-") as home:
        env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": home,
               "TMPDIR": home, "OTEL_SDK_DISABLED": "true", "CI": "true"}
        try:
            result = subprocess.run(command, cwd=root, env=env, capture_output=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return {"status": "timeout", "command": shlex.join(command)}
    transcript = result.stdout.decode(errors="replace") if path.suffix != ".py" else result.stderr.decode(errors="replace")
    counts = {}
    if path.suffix == ".py":
        count = re.search(r"^Ran (\d+) tests? in ", transcript, re.M)
        skipped = re.search(r"skipped=(\d+)", transcript)
        if count:
            counts["tests"] = int(count[1])
            counts["skipped"] = int(skipped[1]) if skipped else 0
    else:
        counts = {key: int(value) for key, value in re.findall(r"^# (tests|pass|fail|skipped) (\d+)$", transcript, re.M)}
    if result.returncode:
        status = "failed"
    elif counts.get("tests", 0) <= counts.get("skipped", 0):
        status = "unverified"
    else:
        status = "passed"
    return {"status": status, "command": shlex.join(command), "counts": counts,
            "duration_ms": round((perf_counter() - started) * 1000), "exit_code": result.returncode}


def instrumentation_patch(root):
    """Draft only the documented Python OpenAI import migration."""
    from difflib import unified_diff
    root = Path(root).resolve()
    patches = []
    supported = {"OpenAI", "AsyncOpenAI", "AzureOpenAI", "AsyncAzureOpenAI"}
    for path in files(root):
        if path.suffix != ".py" or TEST_FILE.fullmatch(path.name):
            continue
        try:
            source = read_source(path)
            tree = ast.parse(source)
        except (OSError, SyntaxError):
            continue
        lines = source.splitlines(keepends=True)
        changed = list(lines)
        for statement in tree.body:
            if (isinstance(statement, ast.ImportFrom) and statement.module == "openai"
                    and statement.level == 0 and statement.lineno == statement.end_lineno
                    and all(alias.name in supported for alias in statement.names)):
                index = statement.lineno - 1
                changed[index] = changed[index].replace("from openai import", "from langfuse.openai import", 1)
            elif (isinstance(statement, ast.Import) and len(statement.names) == 1
                  and statement.names[0].name == "openai" and statement.lineno == statement.end_lineno):
                index = statement.lineno - 1
                changed[index] = changed[index].replace("import openai", "from langfuse.openai import openai", 1)
        if lines != changed:
            relpath = path.relative_to(root).as_posix()
            for line in unified_diff(lines, changed, "a/" + relpath, "b/" + relpath, n=0):
                patches.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(patches)
