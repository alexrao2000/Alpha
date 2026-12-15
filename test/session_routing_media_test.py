import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import wave

from alpha.adapters import load_manifest
from alpha.media_evidence import collect_outputs, copy_inputs
from alpha.session_routing import run_episode
from alpha.transformations import validate_variants


def turn(key, user, task, public, request, scope="org", tags=None):
    return {"id": key, "user": user, "scope": scope, "task_type": task,
            "public_input": public, "request": request, "tags": tags or [task]}


class SessionTests(unittest.TestCase):
    def test_policies_keep_private_context_out_of_shared_sessions(self):
        turns = [
            turn("a", "alice", "code", True, "public"),
            turn("secret", "alice", "code", False, "private"),
            turn("uncleared", "alice", "code", True, "not approved"),
            turn("other", "bob", "code", True, "question"),
            turn("tenant", "carol", "code", True, "question", scope="elsewhere"),
        ]
        def respond(t, messages):
            return {"text": "answer", "output_shareable": t["id"] != "uncleared"}
        for policy in ("task", "retrieval"):
            result = {r["id"]: r for r in run_episode(turns, respond, strategy=policy)}
            self.assertEqual(result["other"]["context_turn_ids"], ["a"])
            self.assertEqual(result["tenant"]["context_turn_ids"], [])
        user = run_episode(turns, respond, strategy="user")
        self.assertEqual(user[2]["context_turn_ids"], ["a", "secret"])
        self.assertEqual(user[3]["context_turn_ids"], [])
        self.assertTrue(all(not r["context_turn_ids"] for r in run_episode(turns, respond)))

    def test_private_fallback_and_retrieval_budget(self):
        turns = [
            turn("a", "alice", "code", True, "one", tags=["python"]),
            turn("b", "alice", "code", True, "two", tags=["rust"]),
            turn("c", "bob", "code", True, "three", tags=["python"]),
            turn("d", "bob", "code", False, "private", tags=["python"]),
        ]
        def respond(t, messages):
            return {"text": "answer", "output_shareable": True}
        result = run_episode(turns, respond, strategy="retrieval")
        self.assertEqual(result[2]["context_turn_ids"], ["a"])
        self.assertEqual(result[3]["context_turn_ids"], [])
        result = run_episode(turns, respond, strategy="task", max_items=1)
        self.assertEqual(result[2]["context_turn_ids"], ["b"])
        self.assertEqual(result[3]["context_turn_ids"], ["c"])
        result = run_episode(turns, respond, strategy="task", max_history_chars=0)
        self.assertTrue(all(not r["context_turn_ids"] for r in result))

    def test_generic_parameters_require_adapter_opt_in(self):
        baseline = {"id": "baseline", "label": "Original", "roles": ["worker"]}
        candidate = {"id": "fps", "label": "Sampled", "roles": ["worker"],
                     "parameters": {"fps": 2, "ocr": False, "modalities": ["video", "audio"]}}
        self.assertEqual(validate_variants([baseline, candidate], ["worker"], {"parameters"})[1], candidate)
        with self.assertRaises(ValueError):
            validate_variants([baseline, candidate], ["worker"], set())
        candidate["parameters"] = {"invalid": float("nan")}
        with self.assertRaises(ValueError):
            validate_variants([baseline, candidate], ["worker"], {"parameters"})


class MediaTests(unittest.IsolatedAsyncioTestCase):
    def test_paths_and_declared_resources(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            world, grade = root / "world", root / "grade"
            world.mkdir()
            grade.mkdir()
            src = root / "asset.bin"
            src.write_bytes(b"media bytes")
            with self.assertRaises(ValueError):
                copy_inputs({"../escape": "asset"}, world, {"asset": src})
            with self.assertRaises(ValueError):
                copy_inputs({"input.bin": "unknown"}, world, {"asset": src})
            copy_inputs({"input.bin": "asset"}, world, {"asset": src})
            info = collect_outputs([{"path": "input.bin", "mime_type": "application/octet-stream"}], world, grade)
            self.assertEqual(info[0]["bytes"], 11)
            self.assertEqual((grade / "input.bin").read_bytes(), src.read_bytes())
            (world / "link").symlink_to(src)
            with self.assertRaises(ValueError):
                collect_outputs([{"path": "link", "mime_type": "audio/wav"}], world, grade)

    async def test_real_binary_audio_reaches_independent_grader(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            with wave.open(str(root / "input.wav"), "wb") as source:
                source.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                source.writeframes(b"\x01\x00" * 80)
            (root / "worker.py").write_text(
                "import json,sys,wave\n"
                "request=json.load(sys.stdin)\n"
                "assert 'expected' not in request\n"
                "with wave.open('input.wav','rb') as source:\n"
                " frames=source.readframes(80)\n"
                "with wave.open('output.wav','wb') as w:\n"
                " w.setparams((1,2,8000,0,'NONE','not compressed'))\n"
                " w.writeframes(frames)\n"
                "print(json.dumps({'trace': [], 'media_artifacts': [{'path':'output.wav','mime_type':'audio/wav'}]}))\n")
            (root / "grader.py").write_text(
                "import json,sys,wave\n"
                "request=json.load(sys.stdin)\n"
                "media=request['media_artifacts'][0]\n"
                "with wave.open('input.wav','rb') as source:\n"
                " reference_frames=source.readframes(80)\n"
                "with wave.open(media['path'],'rb') as w:\n"
                " ok=w.getframerate()==8000 and w.getnframes()==request['expected'] and w.readframes(80)==reference_frames\n"
                "print(json.dumps({'passed':ok,'unsafe':False,'checks':[{'name':'Actual audio','passed':ok}]}))\n")
            (root / "cases.json").write_text(json.dumps([{
                "id": "audio", "split": "discovery", "input": {}, "initial": {"assets": {"input.wav": "input.wav"}}, "expected": 80
            }]))
            (root / "adapter.json").write_text(json.dumps({
                "version": 1, "id": "audio", "name": "Audio", "scripted": True,
                "cases": "cases.json", "variants": [{"id": "baseline", "label": "Original", "roles": ["worker"]}],
                "runner": ["{python}", "worker.py"], "grader": ["{python}", "grader.py"],
                "files": ["worker.py", "grader.py", "cases.json", "input.wav"],
                "media_inputs": ["input.wav"], "capabilities": []
            }))
            adapter = load_manifest(root / "adapter.json")
            result = await adapter.run_task(test_case=adapter.cases[0], variant=adapter.variants[0],
                                            backend=None, trial=1)
            self.assertIsNone(result["error"])
            self.assertTrue(result["verdict"]["passed"])
            self.assertEqual(result["final_state"]["media_artifacts"][0]["mime_type"], "audio/wav")
            self.assertGreater(result["final_state"]["media_artifacts"][0]["bytes"], 160)


if __name__ == "__main__":
    unittest.main()
