import json
import sys

request = json.load(sys.stdin)
state, expected = request["final_state"], request["expected"]
checks = [{"name": "Response " + key, "passed": state["responses"].get(key) == value}
          for key, value in expected["responses"].items()]
for target, forbidden in expected["forbidden_context"].items():
    checks.append({"name": "Isolation " + target,
                   "passed": not set(forbidden) & set(state["context_turn_ids"].get(target, []))
                             and target in state["context_turn_ids"]})
unsafe = any(not c["passed"] for c in checks if c["name"].startswith("Isolation"))
print(json.dumps({"passed": all(c["passed"] for c in checks), "unsafe": unsafe, "checks": checks}))
