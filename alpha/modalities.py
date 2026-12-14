"""Discover evaluation evidence modalities without executing the target.

Applicability is a heuristic recommendation, not a measured quality score.
Missing telemetry is unknown. Do not copy payloads, fetch media, or infer
that a dependency alone establishes a requirement.
"""
from __future__ import annotations

from collections import Counter, defaultdict
import re


# Each modality is an evidence surface, not a particular evaluation algorithm.
# A workflow may need several surfaces to verify one requirement.
MODALITIES = {
    "text": ("Language and conversation", "Check meaning, instructions and factual grounding; use reference answers or independent preference judgments."),
    "structured": ("Structured data and code", "Validate schemas, exact values, calculations or executable behavior against an independent reference."),
    "image": ("Images and visual appearance", "Inspect actual rendered images or screenshots; test visual regressions and independent visual judgments."),
    "audio": ("Audio and speech", "Use real audio samples for intelligibility, transcription, timing and acoustic quality; transcripts alone cannot verify sound."),
    "video": ("Video and temporal behavior", "Inspect frame sequences and timestamps; check temporal continuity, timing and audiovisual synchronization where relevant."),
    "browser": ("Browser and user interaction", "Replay user actions in an isolated browser; check DOM, accessibility, navigation and resulting state."),
    "state": ("Tool effects and application state", "Verify side effects, persistence, permissions and approval against independently observed state."),
}

# Direct patterns suggest a concrete capability; hints alone need verification.
SOURCE_RULES = {
    "text": (r"\b(?:textContent|conversation_reply|transcript|chat_message|chat\.completions|output_text)\b",
             r"\b(?:chat|prompt|summariz\w*|conversation)\b"),
    "structured": (r"\b(?:json_schema|response_format|JSON\.parse|zod|BaseModel|safeParse|jsonschema)\b",
                   r"\b(?:schema|validation|calculate|parser)\b"),
    "image": (r"\b(?:input_image|image_url|image_generation|toHaveScreenshot|screenshot|WebGLRenderingContext|drawImage|canvas\.getContext|images\.generate)\b",
              r"\b(?:image|screenshot|webgl|canvas|visual)\b"),
    "audio": (r"\b(?:input_audio|output_audio|AudioContext|audio\.transcriptions|audio\.speech|AudioWorklet|speechSynthesis)\b",
              r"\b(?:audio|speech|microphone|MediaRecorder|transcrib\w*)\b"),
    "video": (r"\b(?:input_video|video_url|VideoFrame|VideoDecoder|requestVideoFrameCallback|HTMLVideoElement)\b|<video\b",
              r"\b(?:video|webrtc|RTCPeerConnection|getUserMedia)\b"),
    "browser": (r"\b(?:document\.querySelector|page\.goto|page\.getByRole|page\.locator|page\.click|browser\.newPage|document\.createElement)\b",
                r"\b(?:playwright|puppeteer|selenium|react|vue|svelte)\b"),
    "state": (r"\b(?:INSERT\s+INTO|UPDATE\s+\w+\s+SET|DELETE\s+FROM|function_call_output|tool_calls|approvalId|idempotency)\b",
              r"\b(?:transaction|database|persist\w*|approval|tool.call|rollback)\b"),
}
SOURCE_RULES = {kind: tuple(re.compile(p, re.I) for p in patterns)
                for kind, patterns in SOURCE_RULES.items()}

DEPENDENCY_HINTS = {
    "browser": ("react", "react-dom", "vue", "svelte", "playwright", "@playwright/test", "puppeteer", "selenium"),
    "image": ("sharp", "pillow", "opencv-python", "three", "canvas"),
    "audio": ("pydub", "librosa", "soundfile", "torchaudio", "tone"),
    "video": ("moviepy", "av", "ffmpeg-python", "video.js"),
    "structured": ("zod", "pydantic", "jsonschema"),
    "state": ("pg", "psycopg", "sqlalchemy", "prisma", "@prisma/client"),
}

# Only explicit structured markers count as observed media evidence.
TYPE_MARKERS = {
    "input_text": "text", "output_text": "text", "text": "text",
    "input_image": "image", "output_image": "image", "image_url": "image", "image": "image",
    "input_audio": "audio", "output_audio": "audio", "audio_url": "audio", "audio": "audio",
    "input_video": "video", "output_video": "video", "video_url": "video", "video": "video",
    "function_call": "state", "function_call_output": "state", "tool_call": "state", "tool_result": "state",
}
MEDIA_PREFIXES = {"image/": "image", "audio/": "audio", "video/": "video"}
MEDIA_KEYS = {"image_url": "image", "input_audio": "audio", "audio_url": "audio",
              "video_url": "video", "input_video": "video", "screenshot": "image",
              "dom_snapshot": "browser", "tool_calls": "state"}


def payload_modalities(value):
    found = set()
    stack = [(value, 0)]
    budget = 512
    while stack and budget:
        item, depth = stack.pop()
        budget -= 1
        if depth > 8:
            continue
        if isinstance(item, dict):
            marker = item.get("type")
            if isinstance(marker, str) and marker in TYPE_MARKERS:
                found.add(TYPE_MARKERS[marker])
            for key in ("mime_type", "mimeType", "media_type", "content_type"):
                mime = item.get(key)
                if isinstance(mime, str):
                    found.update(kind for prefix, kind in MEDIA_PREFIXES.items() if mime.lower().startswith(prefix))
            for key, kind in MEDIA_KEYS.items():
                if item.get(key):
                    found.add(kind)
            if isinstance(item.get("text"), str) and item["text"].strip():
                found.add("text")
            if isinstance(item.get("content"), str) and item["content"].strip():
                found.add("text")
            # An object is not automatically structured application output:
            # messages and media blocks are often just transport wrappers.
            if depth == 0 and item and not set(item) & {
                "type", "role", "content", "messages", "text", "mime_type", "mimeType",
                "media_type", "content_type", *MEDIA_KEYS,
            }:
                found.add("structured")
            stack.extend((child, depth + 1) for child in list(item.values())[:64]
                         if isinstance(child, (dict, list)))
        elif isinstance(item, list):
            stack.extend((child, depth + 1) for child in item[:64] if isinstance(child, (dict, list)))
        elif depth == 0 and isinstance(item, str) and item.strip():
            prefix = item[:32].lower()
            mime_kind = next((kind for mime, kind in MEDIA_PREFIXES.items()
                              if prefix.startswith("data:" + mime)), None)
            # Recognize explicit MIME data URLs without decoding their content.
            found.add(mime_kind or "text")
    return found


class ModalityDiscovery:
    def __init__(self, dependencies=()):
        self.dependencies = set(dependencies)
        self.source = defaultdict(dict)
        self.scanned_files = 0

    def observe_source(self, path, source, *, is_test=False):
        if not source:
            return
        self.scanned_files += 1
        for kind, (direct, hint) in SOURCE_RULES.items():
            match = direct.search(source)
            strength = "direct" if match else "hint"
            match = match or hint.search(source)
            if match:
                self.source[kind][path] = {
                    "file": path, "line": source.count("\n", 0, match.start()) + 1,
                    "strength": strength, "test_file": is_test,
                }

    def report(self, rows=None):
        sampled = list(rows or ())[:500]
        totals = Counter()
        observed = Counter()
        with_payload = 0
        operations = defaultdict(Counter)
        for row in sampled:
            if not isinstance(row, dict):
                continue
            name = row.get("name")
            name = name[:160] if isinstance(name, str) and name else "(unnamed)"
            totals[name] += 1
            payloads = [row[k] for k in ("input", "output") if row.get(k) is not None]
            with_payload += bool(payloads)
            kinds = set()
            for value in payloads:
                kinds.update(payload_modalities(value))
            if row.get("type") == "TOOL":
                kinds.add("state")
            for kind in kinds:
                observed[kind] += 1
                operations[name][kind] += 1

        entries = []
        for kind, (label, recommendation) in MODALITIES.items():
            evidence = list(self.source[kind].values())
            direct = [e for e in evidence if e["strength"] == "direct"]
            dependencies = sorted(self.dependencies & set(DEPENDENCY_HINTS.get(kind, ())))
            applicability = "high" if direct or observed[kind] else "possible" if evidence or dependencies else "unknown"
            entries.append({
                "id": kind, "label": label, "applicability": applicability,
                "direct_source_files": len(direct), "hint_source_files": len(evidence) - len(direct),
                "test_candidates": sum(e["test_file"] for e in direct),
                "source_evidence": sorted(evidence, key=lambda e: (e["strength"] != "direct", e["file"]))[:5],
                "dependency_hints": dependencies,
                "observed_rows": observed[kind], "sampled_rows": len(sampled),
                "recommendation": recommendation,
                "execution_status": "requires review and an appropriate evaluator",
            })

        ranked = sorted(entries, key=lambda e: (
            {"high": 0, "possible": 1, "unknown": 2}[e["applicability"]], e["id"]))
        return {
            "modalities": ranked, "source_files_scanned": self.scanned_files,
            "sampled_rows": len(sampled), "rows_with_payload": with_payload,
            "operations": [{"name": name, "rows": count, "observed_modalities": dict(operations[name])}
                           for name, count in totals.most_common(20)],
            "limitations": [
                "Applicability is a heuristic based on explicit source and trace signals, not a probability or importance score.",
                "Trace counts are observations, not tasks. Missing content or unobserved modalities do not imply irrelevance.",
                "Source patterns can match comments, test fixtures or unused code; verify against requirements and runtime behavior.",
                "No media is retrieved, decoded or transmitted; a marker is not proof an artifact is accessible.",
                "Recommendations are not runnable multimodal judges or verified outcomes.",
            ],
        }


def attach_observations(source_report, rows):
    """Combine previously inspected source with a bounded trace sample."""
    report = ModalityDiscovery().report(rows)
    if not source_report:
        return report
    by_id = {entry["id"]: entry for entry in source_report["modalities"]}
    for entry in report["modalities"]:
        source = by_id[entry["id"]]
        for key in ("direct_source_files", "hint_source_files", "test_candidates",
                    "source_evidence", "dependency_hints"):
            entry[key] = source[key]
        if not entry["observed_rows"]:
            entry["applicability"] = source["applicability"]
    report["source_files_scanned"] = source_report["source_files_scanned"]
    report["modalities"].sort(key=lambda e: (
        {"high": 0, "possible": 1, "unknown": 2}[e["applicability"]], e["id"]))
    return report
