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

The experimental HAR importer supports local investigation of activity from
cloud browser agents, including sessions started in a web app. It recognizes
explicit structured browser/computer-use records and browser tool messages in
JSON, SSE, NDJSON and received WebSocket data when the HAR contains them. The
recognizers have synthetic test coverage. The actual ChatGPT web replay schema
and completeness of its network capture still require validation.

To collect a sample, open your own completed browser-agent conversation in
Chrome, open DevTools, and select Network. Enable Preserve log, reload the
conversation, and open its browser activity/replay view. Export the network
log using **Save all as HAR (sanitized)**. See the
[Chrome network documentation](https://developer.chrome.com/docs/devtools/network/reference#save-as-har).
Keep the capture and generated files private, since even sanitized HAR exports
can contain sensitive conversation and response content.

```sh
alpha import-browser-har /path/to/session.har --out runs/browser-capture
alpha ui --otel-file runs/browser-capture/traces.otlp.json
```

The output directory must be new. Alpha reads the supplied file offline.
It produces:

- `report.json` with response-body and structured-record coverage, deduplication
  counts, screenshot availability and hints about unrecognized browser schemas.
- `browser-records.jsonl` with observed record metadata, hashed identities,
  source entry/frame and JSON pointer, and screenshot availability.
- `traces.otlp.json` with grouped activity metadata for the local workbench.

Add `--include-content` when the captured tool arguments/results, user
requests and recovered screenshots are needed for private evaluation
development. Alpha adds `user-requests.jsonl` and `screenshots/`, and includes
the observed arguments and results in the records. A screenshot must be
explicitly referenced by a recognized browser record and present in the
capture as embedded image data or a matching image response. Header and
cookie data are excluded from these outputs.

Zero recognized records means the importer has insufficient evidence to
identify browser actions. HAR exports can omit response bodies, streaming
messages and images. Source request times indicate when a record was
retrieved. Activity timestamps depend on explicit fields in the record.
Imported evidence supports retrospective metadata checks and case authoring.
Task success labels and fresh-state replay fixtures need independent
verification before using them to assess model performance.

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
