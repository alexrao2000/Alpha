import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from alpha.case_report import render_case_section, render_cases_only
from alpha.cli import main


def run(variant, *, case_id="links", trial=0, checks=(), passed=True, error=None, tools=()):
    return {
        "case_id": case_id, "trial": trial, "split": "holdout", "variant": variant,
        "verdict": {"passed": passed, "checks": [{"name": name, "passed": value} for name, value in checks]},
        "error": error, "tools": list(tools), "elapsed_ms": 1840,
        "attempts": [{"id": "attempt-one"}],
    }


class CaseReportTest(unittest.TestCase):
    def setUp(self):
        self.variants = [
            {"id": "raw", "label": "Raw Luna"},
            {"id": "guided", "label": "Guided Luna"},
        ]

    def test_keeps_efficiency_separate_from_completion(self):
        checks = [("right_filter", True), ("right_rows", True)]
        report = {"variants": self.variants, "runs": [
            run("raw", checks=checks, tools=[{}] * 7),
            run("guided", checks=checks, tools=[{}] * 16),
        ]}
        html = render_case_section(report)
        self.assertEqual(html.count(">Completed</span>"), 2)
        self.assertEqual(html.count("<strong>2/2</strong>"), 2)
        self.assertIn("<dt>Tool Calls</dt><dd>7</dd>", html)
        self.assertIn("<dt>Tool Calls</dt><dd>16</dd>", html)
        self.assertIn('aria-label="links comparison"', html)

    def test_pairs_same_trial_and_preserves_missing_and_error_states(self):
        report = {"variants": self.variants, "runs": [
            run("raw", checks=[("right_filter", True), ("right_rows", False)], passed=False),
            run("guided", checks=[("right_filter", True)]),
            run("raw", trial=1, passed=False, error="Timed out"),
        ]}
        html = render_case_section(report)
        self.assertEqual(html.count('class="case-comparison-card"'), 2)
        for label in ("Missed", "Unobserved", "Execution error", "Not run"):
            self.assertIn(f">{label}</span>", html)
        self.assertIn("<dt>Tool Calls</dt><dd>—</dd>", html)

    def test_focused_cli_escapes_case_titles_and_emits_only_case_view(self):
        report = {
            "title": "Saved <report>", "case_titles": {"links": "Links <script>"},
            "variants": self.variants, "runs": [run("raw"), run("guided")],
        }
        self.assertIn("Saved &lt;report&gt;", render_cases_only(report))
        with TemporaryDirectory() as temp:
            root = Path(temp)
            evidence = root / "experiment.json"
            evidence.write_text(json.dumps(report))
            self.assertEqual(main(["report", str(evidence), "--cases-only", "--out", str(root)]), 0)
            html = (root / "report.html").read_text()
            self.assertIn("Links &lt;script&gt;", html)
            self.assertNotIn("<script>", html)
            self.assertNotIn("Frozen candidate", html)
