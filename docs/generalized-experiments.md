# Generalized experiments: session routing and media

Alpha's engine compares adapter-defined variants on identical independent
cases, with fresh state, separate grading, model budgets, discovery and
holdout, and paired comparisons. A variant is not limited to removing an
agent. An adapter can opt in to the `parameters` capability and receive a
bounded JSON object (16 KiB) of experimental settings. The baseline uses
the adapter's defaults; other variants override named settings. The adapter
must validate and implement those settings. Alpha does not interpret them as
commands or silently change the underlying application.

## Session routing

Run the synthetic, dependency-free example:

```sh
alpha experiment --adapter examples/session-routing/adapter.json --backend fixture
```

Run the same small synthetic episodes with actual model responses:

```sh
alpha experiment --adapter examples/session-routing/live-adapter.json \
  --backend codex --model YOUR_PINNED_MODEL --trials 1 --max-calls 60
```

These are intentionally small development episodes, not a benchmark of
production routing. The model gateway accounts for each response. Each case
is a complete ordered episode and all sessions are reset between cases,
variants, and trials. The experiment compares:

- Fresh sessions per turn (baseline).
- Persistent private history keyed by authorization scope and user.
- Public-only history grouped by task type inside the same authorized
  sharing scope, with private turns using their own user's private history.
- Isolated turns with selective retrieval of public history based on
  matching task type and tag overlap.

The trusted application must provide the scope, user, task type, tags and
explicit public-input eligibility. Output clearance is separate and must
come from the trusted responder/adapter, not a model's claim of safety.
Only cleared exchanges generated without private context may enter shared
history. The sample live responder permits only the exact echo of a
public synthetic assignment. It does not implement a production
sensitivity classifier. Do not set public eligibility merely because an
LLM says that a turn contains no sensitive data.

History is bounded by character count and number of exchanges. The grader
checks answers and forbidden context exposure independently; final state
also records which turn IDs were included and serialized context characters.
For real applications measure model tokens, cache hits, latency, task
quality, leakage, wrong assumptions and accumulated context effects.
The example sends a reconstructed conversation through the gateway; it
does not use a provider's persistent server-side session API or claim its
cache economics. Add a native session adapter to test that distinction.

## Binary evidence for any modality

The command adapter can carry actual binary inputs and outputs without
base64 embedding them into a prompt:

1. Declare visible media resources in manifest `files` AND `media_inputs`.
   Never list private grader references there. For a case set
   `initial.assets` to a destination-to-resource map such as
   `{"input.wav":"fixtures/audio.wav"}`. Each input is copied into
   the fresh worker and grader directories. Declared files are hashed
   by the existing adapter fingerprint.
2. The trusted worker executes the configured experiment and emits its
   normal trace, textual artifact, final state, and optionally
   `"media_artifacts":[{"path":"output.wav","mime_type":"audio/wav"}]`.
3. Before the world is removed, Alpha copies declared outputs into the
   separate grading directory. The grader receives descriptors and can
   open the actual files. The report retains path, declared MIME type,
   SHA-256, and byte count, not the media itself. Input and output
   paths must be distinct. The MIME declaration is not a file-format
   verification; the grader should decode and verify the bytes.

The adapter bounds input and output sets to 32 files each, 64 MiB per
file and 128 MiB per set. Paths must remain inside the working directory,
and output symlinks are rejected. The existing trusted-code adapter
protocol is not a security sandbox. Do not mount production secrets or
private grader data in an untrusted worker.

Example research questions:

| Modality | Parameters to vary | Independent measurements |
| --- | --- | --- |
| Speech / voice | VAD threshold, codec, chunk size, transcription model | WER, time to first audio, interruptions, actual waveform quality |
| Video | Frame rate, sampling, resolution, context window | Event accuracy, temporal alignment, motion continuity, processing time |
| OCR | Resolution, preprocessing, engine, layout strategy | Character and word error rate, reading order, field accuracy |
| Browser | DOM versus screenshots, action strategy | Verified state, task success, latency |
| Mixed evidence | Available modality set, routing strategy | Quality and incremental cost relative to each ablation |
| Other | Any declared JSON parameters | Independent adapter-specific checks |

The regression suite passes a real WAV file through worker and grader and
checks decoded samples. Audio/video codecs, OCR engines, speech providers,
and modality-specific metrics are supplied by the experiment adapter;
the core does not require a particular library. Model gateway calls
currently use the existing text/structured-output interface. Native
audio/video model streaming and provider-specific billing adapters are
not implemented here. External non-model tools can record chargeable tool
events through the existing protocol, but arbitrary provider inference
outside the gateway is not covered by its request budget. For such
experiments enforce separate limits and account for those costs explicitly.

This separates experiment configuration, execution, evidence transport,
and independent measurement, so extending Alpha does not require a new
experiment engine per modality.
