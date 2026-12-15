"""Compare session routing policies within an independent chronological episode.

Trusted caller supplies authorization scope, eligibility, and output clearance.
A model cannot make a turn eligible for cross-user sharing by labeling itself.
"""
from collections import defaultdict
from copy import deepcopy
import json

STRATEGIES = ("fresh", "user", "task", "retrieval")
MAX_TURNS = 200


def validate_turns(turns):
    if not isinstance(turns, list) or not 1 <= len(turns) <= MAX_TURNS:
        raise ValueError("An episode needs 1–200 ordered turns.")
    ids = set()
    for turn in turns:
        if not isinstance(turn, dict) or set(turn) != {
                "id", "scope", "user", "task_type", "tags", "public_input", "request"}:
            raise ValueError("Invalid session turn; provide trusted routing metadata and request.")
        for key in ("id", "scope", "user", "task_type"):
            if not isinstance(turn[key], str) or not 1 <= len(turn[key].strip()) <= 200:
                raise ValueError("Invalid routing identifier.")
        if turn["id"] in ids:
            raise ValueError("Duplicate turn ID.")
        ids.add(turn["id"])
        if type(turn["public_input"]) is not bool:
            raise ValueError("Public eligibility must be an explicit boolean.")
        if (not isinstance(turn["tags"], list) or len(turn["tags"]) > 30 or
                any(not isinstance(t, str) or not 1 <= len(t.strip()) <= 100 for t in turn["tags"])):
            raise ValueError("Invalid semantic tags.")
        if not isinstance(turn["request"], str) or not 1 <= len(turn["request"]) <= 16000:
            raise ValueError("Request must be bounded text.")
    return deepcopy(turns)


def tag_score(left, right):
    a, b = {t.casefold().strip() for t in left}, {t.casefold().strip() for t in right}
    return len(a & b) / len(a | b) if a or b else 0.0


def bounded(history, max_chars, max_items):
    selected, used = [], 0
    for item in reversed(history):
        size = len(json.dumps(item["messages"], ensure_ascii=False))
        if len(selected) >= max_items or used + size > max_chars:
            continue
        selected.append(item)
        used += size
    return list(reversed(selected))


def run_episode(turns, respond, *, strategy="fresh", max_history_chars=12000, max_items=8):
    """Call trusted respond(turn, messages) with no reference outcomes.

    Each reply returns text, optional model result/usage via the adapter, and
    trusted output_shareable clearance. Only cleared public exchanges may
    enter shared history. Public routing never mixes in private history.
    """
    turns = validate_turns(turns)
    if strategy not in STRATEGIES:
        raise ValueError("Unknown routing strategy.")
    if (type(max_history_chars) is not int or not 0 <= max_history_chars <= 100000 or
            type(max_items) is not int or not 0 <= max_items <= 100):
        raise ValueError("Invalid history budget.")
    users, tasks = defaultdict(list), defaultdict(list)
    results = []
    for turn in turns:
        user = (turn["scope"], turn["user"])
        task = (turn["scope"], turn["task_type"])
        if strategy == "user":
            candidates = users[user]
        elif strategy == "task":
            # Sensitive or uncleared turns stay in a private session.
            candidates = tasks[task] if turn["public_input"] else users[user]
        elif strategy == "retrieval" and turn["public_input"]:
            candidates = [r for r in tasks[task] if tag_score(r["tags"], turn["tags"]) > 0]
            # Most relevant first, with recency as a tie-breaker; then restore
            # chronological order after applying the shared context budget.
            candidates.sort(key=lambda r: (tag_score(r["tags"], turn["tags"]), r["sequence"]))
        else:
            candidates = []
        selected = bounded(candidates, max_history_chars, max_items)
        selected.sort(key=lambda r: r["sequence"])
        messages = [deepcopy(m) for r in selected for m in r["messages"]]
        messages.append({"role": "user", "content": turn["request"]})
        result = respond(deepcopy(turn), deepcopy(messages))
        if (not isinstance(result, dict) or not isinstance(result.get("text"), str)
                or len(result["text"]) > 64000 or type(result.get("output_shareable", False)) is not bool):
            raise ValueError("Responder returned invalid session evidence.")
        entry = {"sequence": len(results), "id": turn["id"], "tags": turn["tags"],
                 "messages": [{"role": "user", "content": turn["request"]},
                              {"role": "assistant", "content": result["text"]}]}
        users[user].append(entry)
        # A response from a private user session must not become shared just
        # because its current input is public. Only public-only context and
        # separately trusted output clearance can admit an exchange.
        public_context = strategy in ("fresh", "retrieval") or strategy == "task" and turn["public_input"]
        if turn["public_input"] and public_context and result.get("output_shareable", False):
            tasks[task].append(entry)
        results.append({"id": turn["id"], "text": result["text"],
                        "context_turn_ids": [r["id"] for r in selected],
                        "context_chars": len(json.dumps(messages, ensure_ascii=False)),
                        "messages": messages, "result": result})
    return results
