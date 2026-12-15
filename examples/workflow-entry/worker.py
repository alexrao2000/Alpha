"""Scripted example of actual prefix elimination, not simulated token savings."""
import json
import sys
from time import perf_counter

from alpha.entry_points import run_plan

request = json.load(sys.stdin)
assert "expected" not in request and "checks" not in request
strategy = request["variant"].get("parameters", {}).get("strategy", "baseline")
times = {}


def execute(stage, parents, initial):
    start = perf_counter()
    try:
        key = stage["id"]
        if key == "retrieve":
            return initial["transactions"]
        if key == "aggregate":
            return {"monthly": [sum(month) for month in parents["retrieve"]]}
        if key == "forecast":
            return sum(parents["aggregate"]["monthly"]) + initial["adjustment"]
        raise ValueError("Unknown stage")
    finally:
        times[stage["id"]] = (perf_counter() - start) * 1000


result = run_plan(request["input"], strategy, execute)
trace = [{"id": item["stage"], "parent_ids": item["parents"], "role": "work",
          "context": {"stage": item["stage"], "kind": item["kind"]},
          "output": {k: v for k, v in item.items() if k not in ("stage", "parents")},
          "elapsed_ms": times.get(item["stage"], 0), "usage": None, "model_calls": 0,
          "execution": "scripted"} for item in result.pop("trace")]
print(json.dumps({"artifact": "", "trace": trace, "tools": [], "final_state": result}))
