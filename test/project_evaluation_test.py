from contextlib import closing
from gzip import compress
from http.client import HTTPConnection
from http.server import HTTPServer
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from alpha.evaluator_probes import evaluate_probes
from alpha.evaluation import ValidationPolicy
from alpha.http_probes import evaluate_http
from alpha.otlp_receiver import handler, metadata_request
from alpha.otlp_source import import_traces
from alpha.project import check_project, inspect_project, instrumentation_patch
from alpha.revision_replay import load_cases, replay
from alpha.workbench import Workbench, WorkbenchStore


class ProjectEvaluationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_source_path_finds_authorized_test_evidence_and_reports_limits(self):
        (self.root / "agent.test.js").write_text("test('retains memory after approval', () => {});\n")
        (self.root / "agent.js").write_text("router.post('/api/chat', handler);\n")
        (self.root / ".env").write_text("OPENAI_API_KEY=private\n")
        (self.root / "package.json").write_text('{"dependencies":{"openai":"^5.0"}}')
        with patch("alpha.project.langfuse_source.configured", return_value=False):
            report = inspect_project(self.root)
        self.assertEqual(report["source"], "source")
        self.assertEqual(report["suites"]["State verification"][0]["line"], 1)
        self.assertEqual(report["endpoints"][0]["path"], "/api/chat")
        self.assertNotIn("private", json.dumps(report))
        with patch("alpha.project.langfuse_source.configured", side_effect=AssertionError):
            app = Workbench(WorkbenchStore(self.root / "workbench.sqlite"),
                            project_root=self.root, source_only=True)
            self.assertEqual(app.initialize()["status"], "source")
            self.assertEqual(app.project["test_count"], 1)
            with self.assertRaisesRegex(ValueError, "--source-only"):
                app.action("/api/snapshot/langfuse", {})

    def test_openapi_cases_use_declared_outcomes_instead_of_example_values(self):
        schema = {"required": ["state", "count"], "properties": {
            "state": {"const": "ready"}, "count": {"example": 42},
        }}
        response = {"responses": {"200": {"content": {"application/json": {"schema": schema}}}}}
        ignored = {"parameters": [{"in": "query", "name": "department"}], **response}
        spec = {"paths": {"/status": {"get": response}, "/search": {"get": ignored},
                           "/changes": {"post": response}}}
        (self.root / "openapi.json").write_text(json.dumps(spec))
        project = inspect_project(self.root, source_only=True)
        self.assertEqual(project["contract_cases"], [{"id": "GET /status", "steps": [
            {"method": "GET", "path": "/status", "status": 200, "equals": {"state": "ready"}},
        ]}])

    def test_runs_a_discovered_python_test_without_env_credentials(self):
        (self.root / "test_sample.py").write_text(
            "import os, unittest\nclass ProviderFree(unittest.TestCase):\n"
            "    def test_example(self):\n        self.assertNotIn('OPENAI_API_KEY', os.environ)\n")
        with patch.dict("os.environ", {"OPENAI_API_KEY": "not for subprocess"}):
            report = check_project(self.root, "test_sample.py")
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["counts"]["tests"], 1)

    def test_drafts_supported_import_with_no_live_code_edit(self):
        filename = self.root / "provider.py"
        source = "from openai import OpenAI, AsyncOpenAI as Async\nfrom openai import APIError\n"
        filename.write_text(source)
        patch_text = instrumentation_patch(self.root)
        self.assertIn("+from langfuse.openai import OpenAI, AsyncOpenAI as Async", patch_text)
        self.assertNotIn("APIError", patch_text)
        self.assertEqual(filename.read_text(), source)
        filename.write_text("from openai import OpenAI")
        self.assertIn("+from langfuse.openai import OpenAI\n\\ No newline", instrumentation_patch(self.root))

    def test_trace_receiver_discards_payloads_before_writing(self):
        raw = {"resourceSpans": [{"scopeSpans": [{"spans": [{
            "traceId": "1" * 32, "spanId": "2" * 16, "name": "chat",
            "startTimeUnixNano": "invalid private timestamp",
            "status": {"code": 2, "message": "private details"},
            "attributes": [{"key": "gen_ai.input.messages", "value": {"stringValue": "private input"}}],
        }]}]}]}
        self.assertNotIn("private", json.dumps(metadata_request(raw)))
        trace = self.root / "traces.jsonl"
        with HTTPServer(("127.0.0.1", 0), handler(trace)) as server:
            worker = threading.Thread(target=server.handle_request)
            worker.start()
            try:
                payload = compress(json.dumps(raw).encode())
                with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as connection:
                    connection.request("POST", "/v1/traces", body=[payload[:10], payload[10:]],
                                       headers={"Content-Type": "application/json", "Content-Encoding": "gzip"})
                    self.assertEqual(connection.getresponse().status, 200)
            finally:
                worker.join(5)
        self.assertNotIn("private", trace.read_text())
        self.assertEqual(import_traces(trace)["rows"][0]["level"], "ERROR")

    def test_probes_distinguish_weak_checks_from_targeted_checks(self):
        fixture = [{"id": "given", "observation": {"output": {"value": 12, "period": "July"}},
                    "faults": [{"field": "output.value", "value": 13},
                               {"field": "output.period", "value": "June"}]}]
        checks = [{"id": "amount", "label": "Amount", "kind": "equals", "field": "output.value", "value": 12}]
        weak = evaluate_probes({"title": "Value only", "checks": checks}, fixture)
        strong = evaluate_probes({"title": "Value and period", "checks": [
            *checks, {"id": "period", "label": "Period", "kind": "equals", "field": "output.period", "value": "July"},
        ]}, fixture)
        self.assertEqual(weak["recall"], .5)
        self.assertEqual(strong["recall"], 1)
        self.assertEqual(strong["false_alarm_rate"], 0)

    def test_http_validation_blocks_nonlocal_destinations_before_any_request(self):
        for host in ("http://192.0.2.1:99", "http://127.0.0.1:99@192.0.2.1:99"):
            with self.subTest(host=host), self.assertRaisesRegex(ValueError, "disposable"):
                evaluate_http(host, [])
        with self.assertRaisesRegex(ValueError, "relative"):
            evaluate_http("http://127.0.0.1:99", [{"id": "bad", "steps": [
                {"method": "GET", "path": "//192.0.2.1:99", "status": 200}
            ]}])

    def test_revision_replay_reexecutes_both_worlds_and_requires_holdout_evidence(self):
        repo = self.root / "repo"
        repo.mkdir()
        def git(*args):
            subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
        git("init")
        git("config", "user.name", "Fixture")
        git("config", "user.email", "fixture@example.invalid")
        (repo / "result.txt").write_text("missed")
        git("add", "result.txt")
        git("commit", "-m", "Baseline")
        (repo / "result.txt").write_text("fixed")
        git("add", "result.txt")
        git("commit", "-m", "Candidate")
        cases = [
            {"id": "found", "split": "discovery", "input": {}, "expected": "fixed"},
            {"id": "held", "split": "holdout", "input": {}, "expected": "fixed"},
        ]
        fixture = self.root / "cases.json"
        fixture.write_text(json.dumps(cases))
        driver = self.root / "driver.py"
        driver.write_text(
            "import json, sys\nfrom pathlib import Path\n"
            "assert json.load(sys.stdin) == {}\nassert not Path('run-marker').exists()\n"
            "Path('run-marker').touch()\nprint(json.dumps(dict(result=Path('result.txt').read_text())))\n")
        report = replay(repo, "HEAD^", "HEAD", fixture, driver, trials=2, policy=ValidationPolicy())
        score = report["phases"]["holdout"]["assessment"]
        self.assertEqual(score["decision"], "inconclusive")
        self.assertEqual(score["quality_delta"], 1)
        self.assertFalse((repo / "run-marker").exists())
        for case in cases:
            case["unit"] = "related"
        with self.assertRaisesRegex(ValueError, "same split"):
            load_cases(json.dumps(cases))
