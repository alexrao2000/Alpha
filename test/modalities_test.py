import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from alpha.modalities import ModalityDiscovery, attach_observations, payload_modalities
from alpha.project import inspect_project


def by_kind(report):
    return {entry["id"]: entry for entry in report["modalities"]}


class ModalityTests(unittest.TestCase):
    def test_empty_evidence_is_unknown(self):
        report = ModalityDiscovery().report()
        self.assertEqual(report["sampled_rows"], 0)
        self.assertTrue(all(e["applicability"] == "unknown" for e in report["modalities"]))

    def test_dependency_is_not_proof_of_image_requirement(self):
        scan = ModalityDiscovery(["react", "@playwright/test", "pillow"])
        scan.observe_source("src/main.ts", "const output = JSON.parse(value)")
        result = by_kind(scan.report())
        self.assertEqual(result["browser"]["applicability"], "possible")
        self.assertEqual(result["image"]["applicability"], "possible")
        self.assertEqual(result["structured"]["applicability"], "high")
        self.assertEqual(result["audio"]["applicability"], "unknown")

    def test_explicit_multimodal_payload_and_metadata_only(self):
        scan = ModalityDiscovery()
        report = scan.report([
            {"name": "describe", "input": [{"type": "input_image", "image_url": "SECRET"},
                                         {"type": "input_text", "text": "PRIVATE"}],
             "output": "description"},
            {"name": "describe", "type": "GENERATION"},
            {"name": "speech", "output": {"type": "output_audio", "data": "SECRET_AUDIO"}},
            {"name": "motion", "input": {"mime_type": "video/mp4", "file": "SECRET_VIDEO"}},
            {"name": "save", "type": "TOOL"},
        ])
        result = by_kind(report)
        self.assertEqual(result["image"]["observed_rows"], 1)
        self.assertEqual(result["text"]["observed_rows"], 1)
        self.assertEqual(result["audio"]["observed_rows"], 1)
        self.assertEqual(result["video"]["observed_rows"], 1)
        self.assertEqual(result["state"]["observed_rows"], 1)
        self.assertEqual(report["rows_with_payload"], 3)
        self.assertEqual(report["sampled_rows"], 5)
        self.assertNotIn("SECRET", json.dumps(report))
        self.assertNotIn("PRIVATE", json.dumps(report))
        describe = next(o for o in report["operations"] if o["name"] == "describe")
        self.assertEqual(describe["rows"], 2)
        self.assertEqual(describe["observed_modalities"], {"image": 1, "text": 1})

    def test_transport_wrappers_not_structured_outputs(self):
        self.assertEqual(payload_modalities({"role": "assistant", "content": "hello"}), {"text"})
        self.assertEqual(payload_modalities({"amount": 100, "currency": "USD"}), {"structured"})
        self.assertEqual(payload_modalities("the image is blue"), {"text"})

    def test_project_source_and_trace_evidence_combined(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "ui.ts").write_text("document.querySelector('button');", encoding="utf-8")
            (root / "ui.spec.ts").write_text("test('render', async () => { await expect(page).toHaveScreenshot(); });", encoding="utf-8")
            profile = inspect_project(root, source_only=True)["modality_profile"]
        before = by_kind(profile)
        self.assertEqual(before["browser"]["applicability"], "high")
        self.assertEqual(before["image"]["test_candidates"], 1)
        self.assertEqual(before["audio"]["applicability"], "unknown")
        after = by_kind(attach_observations(profile, [
            {"name": "speak", "output": {"type": "output_audio"}}
        ]))
        self.assertEqual(after["browser"]["applicability"], "high")
        self.assertEqual(after["image"]["test_candidates"], 1)
        self.assertEqual(after["audio"]["applicability"], "high")
        self.assertEqual(after["audio"]["observed_rows"], 1)
        self.assertEqual(after["browser"]["observed_rows"], 0)


if __name__ == "__main__":
    unittest.main()
