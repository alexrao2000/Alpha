import json
from pathlib import Path
import subprocess
import sys
import unittest


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "analysis-replay"


def invoke(script, payload):
    return json.loads(subprocess.check_output(
        [sys.executable, str(EXAMPLE / script)], input=json.dumps(payload), text=True,
    ))


class AnalysisReplayTest(unittest.TestCase):
    def test_expected_figures_pass_only_when_scope_and_labels_match(self):
        cases = json.loads((EXAMPLE / "cases.json").read_text())
        for case in cases:
            for roles in (["resolve-scope", "calculate", "present"], ["calculate", "present"]):
                with self.subTest(case=case["id"], roles=roles):
                    run = invoke("worker.py", {
                        "input": case["input"], "initial": case["initial"], "variant": {"roles": roles},
                    })
                    payload = {"artifact": run["artifact"], "final_state": run["final_state"],
                               "expected": case["expected"]}
                    self.assertEqual(invoke("grader.py", payload)["passed"], roles[0] == "resolve-scope")

            if case["expected"]["metrics"]["revenue_cents"] != case["expected"]["metrics"]["deal_count"]:
                run = invoke("worker.py", {
                    "input": case["input"], "initial": case["initial"],
                    "variant": {"roles": ["resolve-scope", "calculate", "present"]},
                })
                revenue, count = case["expected"]["metrics"].values()
                swapped = {"artifact": f"revenue_cents: {count}\ndeal_count: {revenue}",
                           "final_state": run["final_state"], "expected": case["expected"]}
                self.assertFalse(invoke("grader.py", swapped)["passed"])
