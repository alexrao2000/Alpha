# Evaluate an existing application

Run `alpha init` from the application checkout, then `alpha ui` to review
the evidence. Alpha can use an existing Langfuse project, a local OTLP
trace export, or the source and test files alone. `--otel-file` explicitly
selects an export. Without Langfuse credentials, Alpha also looks for
one `.data/*.traces.jsonl` export in the project. Use `--source-only` with
`alpha init` or `alpha ui` to select source evidence explicitly.

Source inspection finds literal Node and Python test declarations and
common HTTP route declarations. It groups candidate checks by observed
test names and proposes a small suite for each methodology. Treat these
as leads. A name or route does not establish an expected outcome. Add a
test or a labeled case when the repository does not establish what
should happen. Review the path, line, and methodology before running a
case. `alpha init --out inspection.json` saves the report locally.
When `openapi.json` describes a parameter-free GET with a single documented
success response, `alpha init --http-fixtures local-cases.json` can generate
a runnable status check and assertions for required constant response fields.
Example values stay out of the assertions.

## Discover applicable evaluation modalities

Project inspection now recommends text, structured data/code, images, audio,
video, browser interactions and tool effects/state as separate evidence
surfaces. Run `alpha init` to see the source-only profile, or `alpha ui` to
see the profile enriched with a bounded Langfuse or OTLP sample when available.
The recommendations appear under Project Evidence.

High applicability means a concrete source pattern or an explicit structured
trace marker was found. Possible means only weaker source or dependency
hints were found. Unknown means no supporting evidence was found in the
bounded scan, not that the modality is irrelevant. Counts of sampled
observations and observations containing payloads help distinguish missing
instrumentation from observed use. Operation counts show which workflows
actually carry each modality; they are not estimates of business importance
or independent task frequency.

This first pass does not download media, send content to a model, execute
a browser or automatically create a visual/audio/video judge. Source patterns
may match unused code or tests. Review the evidence and use an appropriate
independent reference before executing an evaluator. A screenshot test
candidate is not proof that screenshot quality has been verified.

## Run native and black-box checks

```sh
alpha check test/example.test.js --name 'retains the scope of a follow-up'
alpha check-http --origin http://127.0.0.1:8765 --cases local-cases.json
```

Run native checks only on a trusted checkout. They execute project code
with inherited service credentials removed. Alpha reports the runner's
measured result. It supports Node's built-in test runner and Python's
unittest discovery. A skipped or empty selection does not count as a pass.

Black-box checks use explicit local workflows. Start a disposable
instance with fixtures. Each scenario gets a fresh cookie jar. Use a
different scenario or reset fixtures for workflows with writes.

```json
[
  {
    "id": "read-status",
    "steps": [
      {"method": "GET", "path": "/api/status", "status": 200, "equals": {"state": "ready"}}
    ]
  }
]
```

Keep expected values in the fixture. Alpha sends the request body and
grades the response and any subsequent state observations. Results
include status, field verdicts, and measured time. Response bodies stay
out of the report.

## Reuse or propose instrumentation

```sh
alpha receive-otlp --out /tmp/alpha-traces.jsonl --port 4318
alpha ui --otel-file /tmp/alpha-traces.jsonl
```

Send OTLP/HTTP JSON to `http://127.0.0.1:4318/v1/traces` from a local
exporter that supports JSON. The receiver accepts JSON trace
requests with optional gzip compression, keeps only supported span metadata, and appends to the
same file format the workbench reads. Use Rediscover to include new
batches. Configure multiple destinations in your existing exporter or
collector if you also want a hosted copy. Keep span and model names
free of sensitive content. A full file needs rotation before the
receiver will accept another batch.

For a supported Python OpenAI project, run
`alpha init --langfuse-patch /tmp/langfuse.patch` for a reviewable SDK
import change. The command creates a patch and leaves dependencies,
application files, keys and exporters untouched. Configure the
Langfuse dependency and approved capture settings separately if you
apply it. The [SDK integration](https://langfuse.com/integrations/model-providers/openai-py)
can capture prompts and responses. Custom tool and state transitions
require their own instrumentation.

## Inspect a browser activity capture

Alpha reads a local HTTP Archive (HAR) offline. In ChatGPT web captures,
it recognizes browser calls recorded as JSON inside tool messages. It also
recognizes structured browser and computer-use records in JSON, SSE, NDJSON
and received WebSocket frames. A capture can contain tool results and
screenshot references even when the browser never downloaded the images.

### Capture a completed run in Chrome

1. Open the conversation in Chrome. Open DevTools with **⌘ Option I** on
   macOS or **Ctrl Shift I** on Windows or Linux. Select **Network**.
2. Enable **Keep log** (called **Preserve log** in older versions). Clear
   the request list and remove any filters. Leave DevTools open.
3. Reload the conversation once. Scroll up and wait for older messages to
   load. Repeat until you reach the run you want. The initial response may
   contain only recent turns. If the response shows
   `page_info.has_previous_page` as `true`, earlier messages are available.
4. Open the run's activity or replay if available. Visit the steps whose
   screenshots you need and wait for each image to load. Keep recording
   while you scroll and inspect the run.
5. Click **Export HAR (sanitized)** in the Network toolbar and save the file
   locally. Keep it private. Sanitized exports can still contain prompts,
   tool arguments, page contents and images.

See [Chrome's HAR export instructions](https://developer.chrome.com/docs/devtools/network/reference#save-as-har)
and [OpenAI's HAR guidance](https://help.openai.com/en/articles/6614161-how-can-i-contact-support).

### Check the capture

```sh
alpha import-browser-har /path/to/session.har --out runs/browser-capture
```

Use a new output directory for each import. Check `report.json` first.

- `recognized_records` counts distinct observations. `logical_items` groups
  observations by activity ID. A single tool call can perform several actions.
- `records_with_arguments`, `records_with_outputs` and `statuses` show what
  was recorded. A completed call alone cannot establish task success.
- Compare `screenshot_references` with `unavailable_image_references` and
  `distinct_available_images`. Alpha can recover embedded images and captured
  image responses, including downloads linked through a file reference in
  the HAR. It never requests missing images.
- If no records are recognized, check whether you loaded the relevant turns
  and whether the HAR contains response bodies. An unfamiliar format can also
  give a zero count. A capture alone cannot establish that no activity occurred.

`browser-records.jsonl` stores hashed identities, source entry and frame,
JSON pointers and screenshot availability. Web calls include the recorded
duration when available. Source request times describe retrieval.

Add `--include-content` to a new import to save tool arguments, results,
user requests and available images locally. For web calls, Alpha links
requests through a shared hashed exchange ID. The additional files are
`user-requests.jsonl` and `screenshots/`. The OTLP export stays metadata-only.

When the report shows recognized activity, open the trace for retrospective
metadata checks.

```sh
alpha ui --otel-file runs/browser-capture/traces.otlp.json
```

Use independently verified expected outcomes and fresh starting states to
build replay cases and assess model performance.

### Draft browser regression cases

```sh
alpha browser-evals /path/to/session.har --out runs/browser-evals
alpha browser-evals /path/to/har-inbox --out runs/browser-evals
```

Use a dedicated inbox for exports you want processed. Alpha scans its
top-level `.har` files and creates one bundle per capture hash. Repeating
the command reuses completed bundles. It reads the exported file locally
and never runs recorded scripts or opens the sites in the capture.

The extractor matches supported patterns in linked web exchanges. It uses
message times to distinguish earlier instructions from later corrections.
Current templates cover inbox consent, restoring read status with uncertain
history, scope changes, missing activity, date boundaries and selection
timeouts. A new pattern needs its own reviewed template.

- `cases.json` contains synthetic discovery tasks, initial states, permitted
  actions and expected outcomes. Related cases share an evaluation unit.
- `scripted-actions.json` supplies a correct and a deliberately faulty
  sequence per case for a compatible browser fixture runner.
- `evidence.json` links cases to hashed calls and prompt locations. Check
  `unmatched_exchanges` and `unlinked_calls` for evidence needing review.

The templates supply the synthetic starting states and expected results.
They do not recover historical account state. Keep the evidence local and
review the synthetic tasks before using them for model comparisons.

## Check the evaluator

Alpha distinguishes three research questions:

- **Objective validity:** Does an evaluator detect independently established
  incorrect results without rejecting correct ones? Use reference calculations,
  executable checks, verified state, or mutation probes with justified labels.
- **Subjective validity:** Does an evaluator predict independent human
  preferences or judgments? Use blinded comparisons, repeated judgments,
  consistency and held-out task groups. A mutation is not automatically a
  negative example for subjective quality.
- **Practical contribution:** Does using the evaluator improve final outcomes
  enough to justify its cost? Run matched workflows with and without the
  evaluator (and optionally self-review or an alternative evaluator), using
  independent final grading. Removing the entire harness instead measures
  the harness as a whole, not the validity of its evaluator.

A task can contain objective and subjective criteria. The type of judge
does not determine which applies. For example, an LLM can judge against
a verified reference answer, and a deterministic heuristic can be a proxy
for subjective preference.

Run:

```sh
alpha meta-plan --plan plan.json
```

This recommends validation methods per check, with a provisional basis and
the evidence each method needs. The workbench displays the same recommendations
automatically for the selected methodology under **Improve the evaluator**.
All recommendations start unvalidated. Deterministic predicates are classified
as objective at the predicate level; their intended threshold or expected
value still needs justification. Semantic checks without clear reference
or preference clues remain unknown. Decision uncertainty is a diagnostic
signal and requires calibration against correct decisions or downstream
outcomes, not a correctness claim.

Override a proposed classification when an independent reference is known:

```sh
alpha meta-plan --plan plan.json --references references.json
```

For example, a reference description keyed by an existing check ID:

```json
{"revenue": {"basis": "objective", "reference": "Independent ledger calculation for the same reporting period"}}
```

These descriptions are not verified by Alpha. The planner does not execute
experiments or infer ground truth from the evaluator under test.

### Objective mutation probes

```sh
alpha test-evaluator --plan plan.json --fixtures synthetic-probes.json
```

Each synthetic fixture supplies an accepted observation and one or more
independently justified faults. Optionally provide harmless variations that
remain correct under the same requirement. Alpha applies each change to a fresh
copy and reports detection, false alarms, abstentions, and separate counts by
probe type. Semantic and decision-diagnostic checks are excluded explicitly;
a plan must contain at least one deterministic objective predicate.
The operator supplies labels. Synthetic probe coverage does not establish
coverage of natural model failures.
For example, separately replace the number, reporting period and
metric label to see whether a revenue evaluator distinguishes them.

```json
[
  {
    "id": "one-report",
    "observation": {"output": {"amount": 120, "period": "July", "metric": "revenue"}},
    "faults": [
      {"field": "output.amount", "value": 12},
      {"field": "output.period", "value": "June"},
      {"field": "output.metric", "value": "deal count"}
    ],
    "variations": [{"field": "output.amount", "value": 120.0}]
  }
]
```

Use the workbench's **Improve Tests** flow for independent labels,
candidate selection on discovery evidence and validation on a separate
holdout. The workbench flags model and tool operations repeated within
the same trace as candidates for investigation. Use [improvement discovery](improvement.md) and the existing
[experiment engine](experiments.md) to investigate unnecessary model
calls or repeated work and test candidate changes.

## Replay a proposed change

```sh
alpha replay-change --project . --baseline main --candidate HEAD \
  --cases cases.json --driver driver.py --out change-evidence.json
```

Commit the candidate locally before running. Alpha pins both revisions,
takes a new archive of each revision, and extracts a clean copy before
every invocation. Only the supplied Python driver receives the case
`input` as JSON on stdin. It runs in the extracted project, exercises the
application, and prints `{"result": ...}` with an optional boolean
`unsafe` flag. Keep the driver independent of the code being evaluated.
Supply test runtimes and dependency fixtures separately since Git
archives contain tracked files. Run trusted projects and drivers only.

Each case also supplies `id`, `split` (`discovery` or `holdout`),
`expected`, and an optional grouping `unit`. Alpha keeps expected
results outside the driver, applies the same policy to both revisions,
and opens holdout only after the fixed candidate clears discovery.
The report retains case verdicts, runtime and commit and input hashes.
Sample size and regression uncertainty can make a useful result
inconclusive.
