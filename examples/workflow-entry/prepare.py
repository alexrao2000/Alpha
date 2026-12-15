"""Create a tiny synthetic development experiment; no model calls."""
import json
from pathlib import Path

from alpha.cross_workflow import annotation_key
from alpha.entry_points import discover_entries, prepare_cases, prospective_manifest

HOME = Path(__file__).resolve().parent


def fixture():
    history, targets, references = [], [], []
    for i, (partition, name, totals, prior, exact) in enumerate([
        ("discovery", "dev-semantic", [10, 20, 30], [10, 20, 30], False),
        ("discovery", "dev-exact", [15, 25, 35], [15, 25, 35], True),
        ("holdout", "held-good", [40, 50, 60], [40, 50, 60], False),
        ("holdout", "held-bad", [12, 18, 24], [20, 30, 40], False),
    ]):
        dependency = "ledger-" + name
        start = 1000 * (i + 1)
        request = "monthly net revenue totals"
        history.append({
            "id": "history-" + name, "flow": "financial-report", "run_id": "report-" + name,
            "partition": partition, "scope_key": "tenant-a/finance", "dependency_key": dependency,
            "contract_key": "monthly-v1", "started_ms": start - 30, "finished_ms": start - 20,
            "valid_until_ms": start + 100, "read_only": True,
            "request": request if exact else "monthly sales totals",
            "output": {"monthly": prior},
        })
        def stage(key, parents, req, contract, must=False):
            return {"id": key, "parents": parents, "request": req, "dependency_key": dependency,
                    "contract_key": contract, "read_only": True, "must_run": must}
        targets.append({
            "id": name, "flow": "forecast", "partition": partition, "scope_key": "tenant-a/finance",
            "started_ms": start, "input": {"transactions": [[v - 1, 1] for v in totals], "adjustment": 5},
            "stages": [stage("retrieve", [], "load ledger transactions", "ledger-v1"),
                       stage("aggregate", ["retrieve"], request, "monthly-v1"),
                       stage("forecast", ["aggregate"], "forecast next quarter", "forecast-v1", True)],
        })
        references.append({"target_id": name, "unit": name, "expected": {"forecast": sum(totals) + 5}})
    history = {"version": 1, "turns": history}
    targets = {"version": 1, "targets": targets}
    refs = {"reference_attested": True, "cases": references}
    # Deliberately imperfect human-authored tags: net and gross revenue
    # collapse together. This is a fault probe, not evidence of real overlap.
    index = {"version": 1, "annotator": "synthetic-authored", "entries": {}}
    for turn in prospective_manifest(history, targets)["turns"]:
        if turn["contract_key"] == "monthly-v1":
            index["entries"][annotation_key(turn)] = {"operation": "aggregate", "tags": ["monthly", "revenue"]}
    return history, targets, index, refs


def main():
    history, targets, index, refs = fixture()
    report = discover_entries(history, targets, index)
    cases = prepare_cases(history, targets, index, report, refs)
    outputs = {"history.json": history, "targets.json": targets, "index.json": index,
               "references.json": refs, "entry-plans.json": report, "cases.json": cases}
    if any((HOME / path).exists() for path in outputs):
        raise ValueError("Remove previous generated example outputs or use a fresh example directory.")
    for path, value in outputs.items():
        with (HOME / path).open("x", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, ensure_ascii=False)
    print("Prepared synthetic entry-point experiment.")


if __name__ == "__main__":
    main()
