"""Replay a follow-up from the previous reply and a frozen set of records."""

import json
import sys


request = json.load(sys.stdin)
initial = request["initial"]
excluded = request["input"]["exclude_customer"]
scope = {}
rows = []
metrics = {}
artifact = ""
trace = []
for role in request["variant"]["roles"]:
    if role == "resolve-scope":
        scope = initial["previous_reply"]
        output = scope
    elif role == "calculate":
        rows = [
            row for row in initial["rows"]
            if row["customer"] != excluded and all(row[key] == value for key, value in scope.items())
        ]
        metrics = {"revenue_cents": sum(row["cents"] for row in rows), "deal_count": len(rows)}
        output = metrics
    elif role == "present":
        artifact = "\n".join(f"{metric}: {value}" for metric, value in metrics.items())
        output = {"answer": artifact}
    trace.append({
        "id": role, "parent_ids": [trace[-1]["id"]] if trace else [], "role": role,
        "context": {}, "output": output, "model_calls": 0, "usage": None,
        "execution": "scripted",
    })
print(json.dumps({
    "artifact": artifact,
    "final_state": {"scope": scope, "customers": sorted({row["customer"] for row in rows}), "metrics": metrics},
    "trace": trace,
}))
