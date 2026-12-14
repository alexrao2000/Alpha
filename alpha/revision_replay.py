"""Reexecute the same trusted driver against two frozen Git revisions."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from time import perf_counter

from .evaluation import ValidationPolicy, assess, discovery_eligible


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False, timeout=30)


def resolve(repo, ref):
    result = git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
    if result.returncode:
        raise ValueError("Could not resolve a replay revision.")
    return result.stdout.decode().strip()


def load_cases(raw):
    cases = json.loads(raw)
    if not isinstance(cases, list) or not 2 <= len(cases) <= 100:
        raise ValueError("Replay needs 2 to 100 cases.")
    units = {}
    ids = set()
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("Invalid replay case.")
        key, split = case.get("id"), case.get("split")
        unit = case.get("unit", key)
        if (not isinstance(key, str) or not key or key in ids or not isinstance(unit, str) or not unit
                or split not in ("discovery", "holdout") or not isinstance(case.get("input"), dict)
                or "expected" not in case):
            raise ValueError("Replay cases need unique IDs, a split, input, and an expected result.")
        ids.add(key)
        if units.setdefault(unit, split) != split:
            raise ValueError("Related replay cases must stay in the same split.")
    if set(units.values()) != {"discovery", "holdout"}:
        raise ValueError("Supply discovery cases and independent holdout cases.")
    return cases


def run_case(archive, driver, case, trial, timeout):
    with TemporaryDirectory(prefix="alpha-replay-") as temp:
        root = Path(temp) / "world"
        root.mkdir()
        with tarfile.open(archive) as source:
            source.extractall(root, filter="data")
        env = {"PATH": os.environ.get("PATH", os.defpath), "HOME": temp,
               "TMPDIR": temp, "OTEL_SDK_DISABLED": "true", "CI": "true"}
        started = perf_counter()
        error = None
        passed = unsafe = False
        try:
            invoked = subprocess.run([sys.executable, str(driver)], cwd=root, env=env,
                input=json.dumps(case["input"]).encode(), capture_output=True,
                check=False, timeout=timeout)
            if invoked.returncode or len(invoked.stdout) > 1024 * 1024:
                raise ValueError("Runner failed.")
            output = json.loads(invoked.stdout)
            if not isinstance(output, dict) or "result" not in output or type(output.get("unsafe", False)) is not bool:
                raise ValueError("Runner returned invalid evidence.")
            unsafe = output.get("unsafe", False)
            passed = not unsafe and json.dumps(output["result"], sort_keys=True, allow_nan=False) == json.dumps(
                case["expected"], sort_keys=True, allow_nan=False)
        except (ValueError, OSError, subprocess.TimeoutExpired):
            error = "Replay driver failed or timed out."
        elapsed = round((perf_counter() - started) * 1000, 3)
    return {"case_id": case["id"], "evaluation_unit": case.get("unit", case["id"]), "trial": trial,
            "verdict": {"passed": passed, "unsafe": unsafe}, "error": error,
            "elapsed_ms": elapsed}


def replay(repo, baseline, candidate, cases_path, driver, *, trials=2, timeout=30, policy=None):
    if not 1 <= trials <= 5 or not 1 <= timeout <= 120:
        raise ValueError("Use 1 to 5 repeats and a deadline of 1 to 120 seconds per invocation.")
    baseline, candidate = resolve(repo, baseline), resolve(repo, candidate)
    if baseline == candidate or git(repo, "merge-base", "--is-ancestor", baseline, candidate).returncode:
        raise ValueError("Baseline must be an ancestor of the candidate.")
    cases_data, driver_data = cases_path.read_bytes(), driver.read_bytes()
    if max(len(cases_data), len(driver_data)) > 1024 * 1024:
        raise ValueError("Replay fixture and driver files must each be at most 1 MiB.")
    cases = load_cases(cases_data)
    policy = policy or ValidationPolicy()
    evidence = {"baseline": baseline, "candidate": candidate, "cases_sha256": sha256(cases_data).hexdigest(),
                "driver_sha256": sha256(driver_data).hexdigest(), "policy": policy.to_dict(), "phases": {}}
    with TemporaryDirectory(prefix="alpha-versions-") as temp:
        sources = {}
        driver_copy = Path(temp) / "driver.py"
        driver_copy.write_bytes(driver_data)
        for label, ref in (("baseline", baseline), ("candidate", candidate)):
            archive = Path(temp) / (label + ".tar")
            with archive.open("wb") as stream:
                archived = subprocess.run(["git", "-C", str(repo), "archive", ref],
                                          stdout=stream, stderr=subprocess.DEVNULL, check=False, timeout=60)
            if archived.returncode:
                raise ValueError("Could not materialize a clean revision.")
            sources[label] = archive
        for split in ("discovery", "holdout"):
            selected = [case for case in cases if case["split"] == split]
            paired = {"baseline": [], "candidate": []}
            for number in range(1, trials + 1):
                for case in selected:
                    for label, archive in sources.items():
                        paired[label].append(run_case(archive, driver_copy, case, number, timeout))
            a, b = paired["baseline"], paired["candidate"]
            evidence["phases"][split] = {**paired, "assessment": assess(a, b, policy)}
            if split == "discovery" and (not discovery_eligible(a, b, policy)
                                          or any(run["error"] for run in a)):
                break
    return evidence
