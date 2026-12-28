"""Exercise the opt-in desktop setup with disposable local session files."""

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from alpha.contracts import ROOT


class DesktopBrowserTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.sessions = self.root / "sessions"
        self.sessions.mkdir()
        self.data = self.root / "private"
        self.timestamp = datetime.now(timezone.utc).isoformat()

    def command(self, *args, failure=False):
        result = subprocess.run([sys.executable, "-m", "alpha", *args], capture_output=True, text=True)
        self.assertEqual(result.returncode, int(failure), result.stderr)
        return json.loads(result.stdout) if not failure else result.stderr

    def desktop(self, *args, failure=False):
        return self.command("desktop-browser", "--data-dir", self.data, *args, failure=failure)

    def event(self, kind, **payload):
        return json.dumps({"type": kind, "timestamp": self.timestamp, "payload": payload})

    def test_setup_and_collection(self):
        self.desktop("collect", failure=True)
        setup = self.command("setup", "--desktop-browser", "--sessions-dir", self.sessions, "--data-dir", self.data)
        self.assertTrue(Path(setup["guide"]).is_file())
        self.assertFalse((self.data / "captures").exists())
        self.assertEqual(self.desktop("collect")["new_browser_calls"], 0)
        events = [
            self.event("session_meta", id="session"),
            self.event("event_msg", type="task_started", turn_id="one"),
            self.event("response_item", type="message", role="user", content=[{"type": "input_text", "text": "private"}]),
            self.event("response_item", type="function_call", namespace="mcp__cua_repl", name="js",
                       call_id="call", arguments=json.dumps({"code": "cua.getTab()"})),
            self.event("response_item", type="function_call_output", call_id="call",
                       output=[{"type": "input_image", "image_url": "data:image/png;base64,AA=="}]),
            self.event("event_msg", type="task_complete", turn_id="one"),
            self.event("event_msg", type="task_started", turn_id="two"),
            self.event("response_item", type="function_call", namespace="mcp__cua_repl", name="js",
                       call_id="other", arguments={"code": "cua.getApp('Notes')"}),
            self.event("event_msg", type="task_complete", turn_id="two"),
            self.event("event_msg", type="task_started", turn_id="three"),
            self.event("response_item", type="function_call", namespace="mcp__cua_repl", name="js",
                       call_id="later", arguments={"code": "cua.listTabs()"}),
        ]
        path = self.sessions / "rollout-one.jsonl"
        path.write_text("\n".join(events) + "\n")
        (self.sessions / "rollout-fork.jsonl").write_text(path.read_text())
        first = self.desktop("collect")
        self.assertEqual(first["new_browser_calls"], 1)
        self.assertEqual(first["new_captures"][0]["images"], 1)
        self.assertNotIn("private", json.dumps(first))
        self.assertEqual(self.desktop("collect")["new_browser_calls"], 0)
        with path.open("a") as stream:
            stream.write(self.event("event_msg", type="task_complete", turn_id="three") + "\n")
        self.assertEqual(self.desktop("collect")["new_browser_calls"], 1)
        self.assertEqual(len(self.desktop("pending")), 2)

    def test_documented_decision_and_retention(self):
        self.command("setup", "--desktop-browser", "--sessions-dir", self.sessions, "--data-dir", self.data)
        guide = (ROOT / "docs/desktop-browser-setup.md").read_text()
        decision = json.loads(guide.split("```json\n")[1].split("```")[0])
        captures = self.data / "captures"
        captures.mkdir()
        raw = captures / (decision["capture_id"] + ".json")
        raw.write_text(json.dumps({"completed_at": "2020-01-01T00:00:00Z"}))
        file = self.root / "decision.json"
        entry = decision["cases"][0]
        original = entry["failing"]
        entry["failing"] = entry["passing"]
        file.write_text(json.dumps(decision))
        self.desktop("submit", file, failure=True)
        self.assertFalse((self.data / "cases.json").exists())
        entry["failing"] = original
        file.write_text(json.dumps(decision))
        self.assertEqual(self.desktop("submit", file)["faults_detected"], 1)
        self.assertEqual(self.desktop("check")["correct_passed"], 1)
        self.assertEqual(self.desktop("retain")["removed_copies"], 1)
        self.assertFalse(raw.exists())
        self.assertEqual(self.desktop("submit", file)["cases"], 1)
        decision["reason"] = "Changed"
        file.write_text(json.dumps(decision))
        self.desktop("submit", file, failure=True)


if __name__ == "__main__":
    unittest.main()
