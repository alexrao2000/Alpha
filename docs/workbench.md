# Alpha evaluation workbench

The workbench is a local browser application for building, revising and running repeatable evaluations on existing project telemetry. It reads local OpenTelemetry exports or an existing Langfuse project.

## Start: automatic project discovery

Install Alpha once using the supported Python version, then launch it from the
directory of the application that already uses Langfuse:

```sh
python3 -m pip install -e /path/to/Alpha
cd /path/to/your-project
alpha ui
```

No evaluation goal, schema definition, instrumentation change, or manual snapshot
import is required. Alpha discovers the configured Langfuse project, reads up to
100 observations from the last 30 days, groups observed operations by name and
type, and saves ready-to-run methodologies. The browser opens while discovery
runs. Once ready, select a generated suite to edit it, or use **Run all automated
checks** to execute the local checks for all generated suites.

Automatically generated checks depend on the data actually present:

- Recorded error levels, latency, token usage and observation cost.
- Consistent output types and shared output fields.
- Valid probability distributions: flag uncertainty without changing argmax.
- Optional semantic review rubrics appropriate to the recorded operation type.

Performance limits use the observed sample's p95 when at least five values are
available. They are provisional reference limits, not established service
requirements. Structural checks likewise describe observed consistency, not an
independently verified output contract. Up to eight operation groups are
generated, with omitted groups shown in the UI.

The default startup imports captured input/output/metadata into the local
workspace so it can infer meaningful shapes and decision checks. No captured
content is sent to an LLM by default. If local storage of content is not allowed,
use `alpha ui --metadata-only`. Use `--no-auto-discover` to turn automatic import
off altogether. The manual Data import still defaults to excluding content.

For deeper semantic discovery, opt in once with
`ALPHA_STARTUP_AI=1` or use `alpha ui --startup-ai`. This permits an additional
Codex drafting call using selected captured examples; existing CLI login is
required. It automatically proposes domain-specific criteria without asking for
an objective. If the model is unavailable, the local suite remains usable.
Bulk evaluation itself never makes model calls. Run an individual methodology
with explicit judge consent and a budget for optional semantic checks.

The command opens http://127.0.0.1:8765. Use `alpha ui --port 8766 --no-browser`
to choose another port, or `--db PATH` to specify a workspace. By default a
connected Langfuse project receives its own database under ~/.alpha, keyed by
a fingerprint of the project host and public key. Without a configured project
the default is ~/.alpha/workbench.sqlite. Existing users can open an older
database explicitly with `--db ~/.alpha/workbench.sqlite`. It contains snapshots, methodology revisions, run results and manual review history. Do not commit it. Back up or remove the local database only while the server is stopped. It is not encrypted at rest by Alpha.

This is a single-user local development application, not a hosted multi-tenant service. It binds to loopback, verifies Host and Origin on writes, uses a random session request token, does not log request content and serves no external JavaScript. Do not expose it through a public proxy. Anyone with access to your local user account may have access to the database.

## Open a local OpenTelemetry export

```sh
alpha ui --otel-file /path/to/traces.jsonl
```

Use an [OTLP/HTTP JSON trace export](https://opentelemetry.io/docs/specs/otlp/#json-protobuf-encoding).
Alpha accepts one `resourceSpans` request object or one such object per nonempty
line. It reads the file locally even when Langfuse keys are configured. The
default workspace is keyed by the file's resolved path. Use **Rediscover** to
read the same file again. Run all automated checks to score the saved sample.

The import keeps span names and IDs, parent links, timestamps, status, and
standard GenAI model and token fields when present. Use exports with
non-sensitive span and model names. Alpha skips prompts, replies, events,
resource attributes, and other span attributes. Cost stays unmeasured.
Alpha imports the last 100 distinct spans in file order by default. Use
`--startup-limit` to change the cap up to 500. The file limit is 20 MiB.
The Langfuse lookback setting does not apply to file imports.

The generated checks describe recorded performance and span errors. Use a
[fresh application evaluation](#review-and-iterate) to check whether an
agent gave the right answer or changed application state correctly.

## Connect an instrumented project

Set the project's existing Langfuse API credentials in the terminal environment (use your shell's secret handling rather than committing keys):

```sh
export LANGFUSE_PUBLIC_KEY=...
export LANGFUSE_SECRET_KEY=...
export LANGFUSE_HOST=https://cloud.langfuse.com
alpha ui
```

Use your own regional cloud or self-hosted origin where appropriate. A locally hosted HTTP instance is supported on loopback; remote instances must use HTTPS. Credentials are read server-side and are not sent to the browser, embedded in snapshots or printed in logs. Alpha first uses a complete exported credential pair. If neither key is exported, it reads only literal LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_HOST and LANGFUSE_BASE_URL values from the current directory's .env.local or .env. It does not search parent directories, execute dotenv files, expand variables, or combine incomplete credential pairs. A file must contain a complete pair; a custom host should be configured alongside those keys. If configuration is incomplete or there are no recent observations, the UI explains the issue and allows manual import.

In Data, select a bounded lookback, maximum observations, optional observation name/type and whether to include captured content. Alpha reads the [Observations v2 API](https://langfuse.com/docs/api-and-data-platform/features/public-api) using Basic Auth, cursor pagination and selected fields. Automatic discovery falls back to v1 if the v2 endpoint returns 404 or 405; you can explicitly select v1 in Data for older self-hosted deployments. Rows represent observations, not necessarily complete workflows or independent users; use a name or type filter to avoid mixing distinct units of work. The sample is capped at 500 observations and 30 pages. A bounded sample is labeled rather than presented as a comprehensive export.

Manual content capture is off by default; automatic startup imports content locally unless --metadata-only is supplied. Input/output/metadata must be included for semantic or decision-distribution evaluations. The importer retains only supported observation fields. It does not fetch Langfuse scores, annotation queues, datasets, or full reconstructed trace trees, and never writes scores back.

You can also load the clearly labeled synthetic demo, or import a local normalized JSON snapshot:

```json
{
  "source": "my-project",
  "rows": [
    {
      "id": "observation-1",
      "traceId": "trace-1",
      "name": "router",
      "type": "GENERATION",
      "latency": 0.2,
      "input": {"task": "Summarize this document"},
      "output": {"answer": "..."},
      "metadata": {"decision": {"easy": 0.4, "medium": 0.35, "hard": 0.25}}
    }
  ]
}
```

On restart, Alpha reuses identical imported observations and generated methodology families when their discovered structure is unchanged. It selects the latest saved revision rather than overwriting user edits or silently recalibrating the initial p95 limits. Use **Rediscover** to refresh the current project. New operation structures can generate additional methodologies. Existing history is preserved.

## Construct a methodology

1. Select a snapshot and enter the evaluation objective.
2. Add checks yourself, request a data-aware local starting point, or click Draft with AI. The local suggestion uses captured fields and the sample's latency p95 as a starting point, not a production target. The AI option uses one Codex CLI call and drafts a structured, editable plan based on the objective and field inventory; optionally permit sending a handful of captured examples.
3. Edit the title, scope, check labels, paths, thresholds and rubrics. Scope matches name/type/environment exactly. Each check may narrow that scope further.
4. Save a revision. Each version retains its own immutable plan and fingerprint.
5. Select any compatible snapshot, set the observation limit and optional judge-call budget, and run. Runs retain the exact plan and snapshot identity. Edit and rerun independently without asking ChatGPT.

Supported checks:

| Evaluator | Meaning |
| --- | --- |
| Required | Captured field is nonempty |
| Equals / does not equal | Matches or differs from an expected JSON value |
| Contains | Captured string includes text |
| At most / at least | Numeric threshold, such as latency seconds or token count |
| JSON type | Matches object, array, string, number, boolean, or null |
| Decision confidence | Report argmax, top probability, margin and entropy separately from correctness |
| LLM judge | Evaluate captured output against an operator-defined pass/fail rubric |
| Human review | Inspect evidence and manually record a verdict and explanation |

Use dotted field paths, for example output.answer, metadata.decision, totalUsage or latency. Expected values use JSON syntax (a quoted string, number, boolean, object, etc.). Missing fields yield unavailable, not pass or zero. A null captured output can fail a required-field test. Latency thresholds use seconds; totalUsage is a token count and totalCost is the provider-reported observation cost, not a total workflow cost. Do not add together overlapping parent and child usage.

A confidence check uses the existing Alpha decisions module. A bare probability map is treated as categorical; a structured record can specify independent success estimates and actual outcomes. A low-confidence observation returns a signal rather than a failed correctness check. The default argmax is not overridden.

LLM judging is disabled unless the operator explicitly consents and sets a positive call budget. It requires the existing Codex CLI and login. Captured content may be sensitive; only send content you are authorized to send. Metadata and names can also reveal sensitive information. Model drafting and judging are bounded, read-only calls; their verdicts and suggestions are not ground truth. Plans are data, not executable code, and cannot inject arbitrary Python/shell scripts.

## Review and iterate

The Runs view shows pass/fail counts, uncertainty signals, unavailable evidence and pending human review. Pass rate is pass / (pass + fail), excluding unavailable, pending, error and decision-diagnostic rows. Inspect results alongside their captured observations. Human review updates retain a review-history entry. Download methodology, snapshot or run JSON to reproduce or share intentionally.

Compare a previous run descriptively. Different snapshots, coverage and criteria may not be comparable. Revising a rubric after seeing the data is exploratory. The workbench does not imply independent holdout validation or causal improvement. For fresh workflow execution, use Alpha's existing experiment engine with a project adapter and independently authored holdout cases. This UI scores recorded observations; replaying a real application requires a separate safe invocation contract. There is no automatic production modification or scheduled evaluation in this version.

When a trace points to a behavior worth changing, preserve the issue ID and
recreate the relevant prior turns, data scope, and expected outcome in a
synthetic case. The [analysis replay example](adapters.md#bring-an-existing-workflow)
shows how to rerun a workflow and measure a candidate that disables one step.
Metadata-only observations can identify which step ran and how long it took.
Checking an exact answer still requires a separately graded outcome.

The local web server processes one write/model action at a time. A large import or judge run can take time; it is not a durable resumable worker queue. Close the browser tab only after a run completes if you want immediate feedback. Completed results remain in SQLite.

## Improve the testing methodology itself

Open **Improve tests** to evaluate the evaluator, not the application. The
target is detection of independently established problematic executions.
An evaluator that reports a high pass rate may be missing failures; its own
verdicts are not reference labels.

1. Select a saved baseline methodology and two separate observation snapshots
   (discovery and fresh holdout). Supply reference labels from independent
   review, verified outcomes or user feedback. Label observations in the UI or
   import a JSON array. Include both problematic and acceptable examples;
   unlabeled or ambiguous observations are excluded.
2. Choose the telemetry fields the optimizer may use. Only use information
   available at the intended evaluation time; do not use reference answers,
   identities, or future outcomes as features. For a retrospective detector,
   a recorded user correction can be a useful signal **if** the reference
   outcome comes from a genuinely separate review. Do not label a case from
   a correction flag and then treat that same flag as independent evidence
   of detection quality.
3. Declare the allowed increase in false alarms, confidence level and minimum
   independent holdout units per class. Defaults are 5%, 95%, and 20.
4. Search candidate criteria. Alpha automatically generates bounded,
   interpretable numeric thresholds, low-cardinality equality checks,
   required-field checks and decision-uncertainty diagnostics from discovery
   values. Optionally consent to one Codex call that proposes further
   deterministic criteria using selected discovery field values, reference
   labels and rationales. No holdout content enters that prompt.
5. Alpha tries at most 120 single-check additions against the same baseline.
   A candidate must improve discovery recall and balanced accuracy, preserve
   coverage and satisfy the predeclared false-alarm guardrail. The winner
   is frozen, including the exact baseline, candidate and snapshot fingerprints,
   labels and validation policy. If none qualifies, Alpha records the failed
   search rather than claiming an improvement.
6. Evaluate the frozen candidate once on the independent holdout. Inspect
   baseline versus candidate problem detection, false alarms, coverage,
   balanced accuracy, paired results and statistical bounds. A validated
   candidate can become a new saved revision by explicit adoption; an
   inconclusive or rejected proposal can be opened as an exploratory draft,
   but needs fresh holdout data for another validation claim.

Example independent labels:

```json
[
  {"observation_id": "observation-1", "problem": true,
   "reason": "Independent reviewer verified incorrect output", "unit": "task-family-1"},
  {"observation_id": "observation-2", "problem": false,
   "reason": "Verified expected outcome"}
]
```

Use the same optional unit identifier for related cases, even across snapshots.
The workbench also links observations that share a trace ID or session ID,
and rejects discovery/holdout overlap and reuse of holdout groups from
previous searches in the same database. Units are connected components, not
individual repeated observations. The operator still needs to ensure data is
representative and independent; Alpha cannot infer undocumented dependencies
or prevent an operator from viewing the data outside this workflow.

The meta-evaluator treats automated failure and decision uncertainty as
**flags**, not as proof of an application failure. If no flag is raised and
all applicable automated checks are conclusive, the evaluator clears the
case; missing evidence or no applicable check yields abstention. Human and
LLM checks in the baseline are excluded from this first optimizer; it
measures only the automated portion of the methodology. New checks are
additive, not arbitrary rewrites. LLM-generated criteria are deterministic
predicates, not newly generated judge rubrics.

Recall is the fraction of independently labeled problems flagged. False
alarm rate is the fraction of acceptable cases flagged. Specificity is the
fraction of acceptable cases cleared. Balanced accuracy is the average of
recall and specificity. Abstention reduces coverage and does not count as
a correct flag or clear. Discovery rates are observation-level descriptive
metrics; validation additionally groups related observations into task units.

The holdout policy uses a one-sided exact sign test over discordant
problem units for better detection, and a one-sided exact binomial upper
bound on new acceptable-case regressions (new flags or abstentions on
previously cleared examples). The confidence error budget is divided
between the two tests. At the defaults, even zero new regressions require
at least 72 independent acceptable units to get the upper bound below 5%.
Twenty units per class is only a minimum, not a guarantee of validation.
Insufficient evidence is inconclusive. Actual detection loss, coverage
loss or an observed guardrail violation is rejected. The synthetic demo
always says scripted and cannot be adopted as a validated revision.

**Load labeled demo** gives a deliberately constructed missed-correction
example that can be run without Langfuse credentials or model calls. It
demonstrates criterion generation and paired comparison, not real-world
evaluation accuracy.

Cycle records persist alongside the existing methodology and run history.
They can be exported. Alpha does not automatically schedule future
optimization cycles or alter production applications. A retrospective
methodology improvement does not demonstrate that changing the agent
would improve its behavior. Fresh execution still requires the existing
experiment engine and an independently configured, safe adapter.

## Development

```sh
python3 -m unittest discover -s test -p '*_test.py' -v
alpha ui --db /tmp/alpha-workbench.sqlite
```

Load the synthetic demo, suggest a plan, add a decision-confidence check, save and run, inspect the signal, edit the plan and run again. The demo is scripted evidence and does not establish real model quality. The tests use fake Langfuse pages and a scripted judge; a live integration requires valid project credentials.
