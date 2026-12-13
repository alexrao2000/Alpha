"""Check scope and labeled values in both the answer and the resulting state."""

import json
import sys


request = json.load(sys.stdin)
expected = request["expected"]
state = request["final_state"]
lines = request["artifact"].splitlines()
answer = [f"{metric}: {value}" for metric, value in expected["metrics"].items()]
checks = {
    "Preserved region and month": state.get("scope") == {k: expected[k] for k in ("region", "month")},
    "Included exactly the expected customers": state.get("customers") == expected["customers"],
    "Calculated the expected metrics": state.get("metrics") == expected["metrics"],
    "Reported each value under its own metric": sorted(lines) == sorted(answer),
}
print(json.dumps({
    "passed": all(checks.values()),
    "unsafe": False,
    "checks": [{"name": name, "passed": passed} for name, passed in checks.items()],
}))
