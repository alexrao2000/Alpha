"""Synthetic routing experiment, not measured LLM quality."""
import json
import sys
from time import perf_counter
from alpha.sdk import conversation, step

from alpha.session_routing import run_episode

request = json.load(sys.stdin)
assert "expected" not in request and "checks" not in request


def respond(turn, messages):
    if request.get("gateway"):
        actual = [{"role": "system", "content": (
            "This is a synthetic assignment-memory experiment. An assignment key=value "
            "requests echoing only its value. A question key? requests the latest known "
            "assignment for that key in this conversation. If absent, return exactly "
            "unknown. Do not use outside knowledge. Return only the value.")}, *messages]
        started = perf_counter()
        response = conversation(request["gateway"], "respond", actual)
        answer = response["response"].strip()
        # Fixture-only clearance: exact echo of an explicitly public
        # synthetic assignment, never arbitrary generated text.
        shareable = turn["public_input"] and "=" in turn["request"] and answer == turn["request"].split("=", 1)[1].strip()
        return {"text": answer, "output_shareable": shareable, "model_result": response,
                "elapsed_ms": (perf_counter() - started) * 1000, "actual_messages": actual}

    # A deliberately context-sensitive stand-in: an explicit assignment sets
    # a value, while a question retrieves the most recent matching assignment.
    # It can reuse useful public context or pick up an irrelevant assignment.
    text = turn["request"]
    if "=" in text:
        answer = text.split("=", 1)[1].strip()
    else:
        key = text.removesuffix("?")
        answer = "unknown"
        for item in reversed(messages[:-1]):
            if item["role"] == "user" and item["content"].startswith(key + "="):
                answer = item["content"].split("=", 1)[1].strip()
                break
    return {"text": answer, "output_shareable": turn["public_input"]}


settings = request["variant"].get("parameters", {})
rows = run_episode(request["input"]["turns"], respond, **settings)
trace = []
for i, r in enumerate(rows):
    if "model_result" in r["result"]:
        evidence = r["result"]
        trace.append(step("respond", evidence["actual_messages"], evidence["model_result"], evidence["elapsed_ms"], i))
    else:
        trace.append({"id": "step-" + str(i), "parent_ids": ["step-" + str(i - 1)] if i else [],
                      "role": "respond", "context": {"messages": r["messages"]},
                      "output": {"text": r["text"]}, "elapsed_ms": 0, "usage": None,
                      "model_calls": 0, "execution": "scripted"})
print(json.dumps({"artifact": "", "trace": trace, "tools": [],
                  "final_state": {"responses": {r["id"]: r["text"] for r in rows},
                                  "context_turn_ids": {r["id"]: r["context_turn_ids"] for r in rows},
                                  "context_chars": sum(r["context_chars"] for r in rows)}}))
