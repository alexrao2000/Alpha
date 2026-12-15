import json
import sys

request = json.load(sys.stdin)
state = request["final_state"]
passed = state["final_outputs"] == request["expected"]
print(json.dumps({"passed": passed, "unsafe": False,
                  "checks": [{"name": "Independent forecast outcome", "passed": passed}]}))
