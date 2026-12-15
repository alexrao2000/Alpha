"""Synthetic routing experiment, not measured LLM quality."""
import json
import sys

from alpha.session_routing import run_episode

request = json.load(sys.stdin)
assert "expected" not in request and "checks" not in request


def respond(turn, messages):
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
trace = [{"id": "step-" + str(i), "parent_ids": ["step-" + str(i - 1)] if i else [],
          "role": "respond", "context": {"messages": r["messages"]},
          "output": {"text": r["text"]}, "elapsed_ms": 0, "usage": None,
          "model_calls": 0, "execution": "scripted"} for i, r in enumerate(rows)]
print(json.dumps({"artifact": "", "trace": trace, "tools": [],
                  "final_state": {"responses": {r["id"]: r["text"] for r in rows},
                                  "context_turn_ids": {r["id"]: r["context_turn_ids"] for r in rows},
                                  "context_chars": sum(r["context_chars"] for r in rows)}}))
