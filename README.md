# Alpha

Alpha is an open-source evaluation workbench for agent applications. Use existing traces, tests, or browser fixtures to define what a workflow should do, check whether your evaluators catch real failures, and replay candidate harness changes from fresh state. Compare task success, latency, and model usage with the same inputs and grader.

The goal is to make agent improvements reproducible. Alpha separates discovery from holdout, keeps reference outcomes outside the agent runtime, and reports when the evidence is too limited to support a change.

![Alpha harness circuit with the research component selected, paired variant results and case evidence](docs/screenshots/harness-ablation.jpg)

*Built-in scripted development fixture. The displayed pass rates and latencies are fixture measurements.*

## Public benchmark data

[Alpha Evals on Hugging Face](https://huggingface.co/datasets/arao519/alpha-evals) is an MIT-licensed collection of **201 synthetic browser workflow cases** and a small **evaluator-generation benchmark**. Each browser case specifies where the user starts, what they want, and what observable behavior counts as success. The collection covers routine checks such as a download or clipboard round trip as well as multi-step workflows like streaming chat and undoing a reviewed edit. It also includes synthetic regressions derived from browser traces, covering UI layout stability, visual review, semantic metadata and evaluation evidence.

Load the browser cases from the `discovery` split. The cases specify what to test. A browser fixture and a grader exercise the behavior. Use unseen workflows and independently verified outcomes to assess generalization.

```python
from datasets import load_dataset

cases = load_dataset("arao519/alpha-evals", split="discovery")
```

## Recommended agent evaluation

These are evaluation and improvement practices we recommend when applicable to an agent. Alpha supports established approaches such as regression testing, controlled comparisons, automated test generation, evaluator calibration and prompt optimization. We continue to refine and benchmark their implementation; this is normal product development, not a separate research hypothesis. Individual changes still need validation on the target application.

| Method | What to evaluate |
| --- | --- |
| Task outcomes and regression tests | Correctness, task completion, instruction following, grounding, tool effects, permissions, and actual application state. Use independently verified expected outcomes. |
| Baseline comparisons and ablation | Compare native models with harnesses; vary or remove roles, tools, prompts, context, memory, and other components to measure their contribution. |
| Evaluator validation | Use independently labeled examples, known failures, harmless variations, and human calibration where appropriate. Measure false positives and missed failures. |
| Automated evaluation development | Generate candidate tests from source and traces, refine judge rubrics, and validate generated criteria against independent references before relying on them. |
| Iterative agent improvement | Compare prompt and harness changes, critique-driven revisions, and alternative routing policies against fixed baselines on the same tasks. |
| Modality-aware evaluation | Evaluate the actual evidence required by the task, including text, images, audio, video, or browser state. A transcript alone cannot establish audio or visual quality. |
| Cost, latency, and reliability | Measure quality alongside time, model and tool usage, and cost; repeat trials, separate discovery and holdout, and report uncertainty. |

The applicable checks depend on the agent's intended behavior. Broader benchmarks, integration coverage, and improved tooling are ongoing engineering work. For example, the [evaluator-generation benchmark](https://github.com/alexrao2000/Alpha/pull/18) and [generalized media and session-policy experiment infrastructure](https://github.com/alexrao2000/Alpha/pull/21) were merged into parent branches and still need integration into the default branch. Session-policy comparisons are one example of the general experiment engine, not a separate research program.

### Side-by-side case reports

Experiment reports show the recorded outcome, criteria, tool calls, model attempts, and wall time for each variant on the same case and trial. Expand the original run evidence to inspect its trace. A missed criterion stays distinct from an unobserved criterion or a run that was never executed.

Use `alpha report experiment.json --cases-only --out runs/case-review` to render a focused HTML comparison from saved evidence without rerunning the agents.

### Evaluation workbench

Install Alpha once and run `alpha ui` from an application directory that already uses Langfuse. Alpha detects existing exported keys or literal project `.env`/`.env.local` settings, imports a bounded sample automatically, and constructs ready-to-run methodologies scoped to the project's observed operations. No goal, schema, or manual import is required. Run all automated checks with one click, or edit the generated methodologies. Captured content stays local by default; `--metadata-only` avoids importing it, `--no-auto-discover` disables startup import, and `--startup-ai` explicitly enables an optional semantic drafting call. Use the AI drafting action or create your own tests, save revisions, execute them and compare results without an assistant. Snapshots and runs are stored in local SQLite. See [the workbench guide](docs/workbench.md) for setup, data boundaries and the distinction between retrospective scoring and fresh application execution.

With a local OpenTelemetry trace export, run `alpha ui --otel-file traces.jsonl`.
Alpha generates and runs metadata checks from OTLP JSON or JSONL without a
Langfuse account or a collector connection. See [OpenTelemetry file import](docs/workbench.md#open-a-local-opentelemetry-export).

For a browser activity capture saved locally as HAR, the experimental
`alpha import-browser-har capture.har --out runs/browser-capture` command
reports recoverable structured actions and screenshot coverage. The generated
OTLP file opens in the workbench for metadata checks. See
[browser capture import](docs/project-evaluation.md#inspect-a-browser-activity-capture)
for the capture workflow, evidence formats, and validation limits.
Use `alpha browser-evals /path/to/har-inbox --out runs/browser-evals` to
draft synthetic discovery cases from supported web browser exchanges.

The **Harness** workspace discovers source-registered steps, candidate functions, and trace nesting, then finds compatible local replay adapters. Select components to remove individually, compare them with the full harness using fresh task state, and inspect quality, latency, estimated cost (when priced), and paired case outcomes. See [harness discovery and ablation](docs/harness.md).

The circuit presents measured impacts directly on each component. Select an impact or comparison row to inspect the recorded cases in the inspector beside the circuit. Experiment settings can stay collapsed while reviewing evidence. The visual design was developed using [Marble](https://github.com/alexrao2000/Marble), including two autonomous critique and revision cycles evaluated against scripted browser workflows and blind visual comparison.

```sh
alpha harness discover --project .
alpha harness run --project . --adapter examples/adapter/adapter.json --limit 2 --concurrency 4 --out ablation.json
```

The **Improve tests** workspace evaluates your evaluator against independently labeled observations. It searches for missed-problem criteria on discovery examples, freezes the best candidate, and compares it on fresh holdout task units. Validated candidates can become a new methodology revision. Load the labeled synthetic demo to explore the loop without credentials. See [the meta-evaluation guide](docs/workbench.md#improve-the-testing-methodology-itself).

Use `alpha init` to discover test candidates from a checkout. See the
[project evaluation guide](docs/project-evaluation.md) for native tests,
local HTTP workflows, telemetry-free onboarding, OTLP reception, evaluator
fault probes, and replaying a change against a frozen baseline.

### Validate the evaluations themselves

Alpha recommends validation methods per criterion: independently verified
answers and fault/harmless-variation probes for objective requirements,
held-out human preferences for subjective requirements, and controlled
with/without comparisons for practical contribution. Mixed tasks can use
both kinds of reference. Run `alpha meta-plan --plan plan.json` or view
the recommendations under **Improve the evaluator**. Inferred criteria
start unvalidated. See [evaluator validation](docs/project-evaluation.md#check-the-evaluator).

### Workflow experiments

- **Uncertainty-aware decisions:** exact task-level confidence bounds, repeated trials, imperfect baselines, and explicit inconclusive results.
- **Bring your own fleet:** a command adapter protocol with separate workflow and grader processes, plus three pinned native workflows.
- **Richer candidates:** role removal, deterministic or conditional review, prompt and context changes, per-role model routing, and combinations.
- **Tradeoffs:** frozen cheapest, fastest, and highest-quality choices, a validated frontier, cached tokens, failed attempts, and explicit price estimates.
- **Long runs:** shared request, observed-token, and deadline budgets; durable checkpoints; explicit hash-checked resume.

See the [experiment guide](docs/experiments.md) and [adapter protocol](docs/adapters.md). The [contextual analysis replay](docs/adapters.md#bring-an-existing-workflow) shows how to isolate a deterministic step within one assistant and check scope, matching records, and labeled figures. Try the expanded scripted search with `alpha experiment --backend fixture --search expanded`. These tests remain scripted; they do not establish model savings.

### Test an independently built fleet

Alpha now runs the published [CrewAI Game Builder](https://github.com/crewAIInc/crewAI-examples/tree/da94a91e691e1cf5b3151416bb15b5b62729bea8/crews/game-builder-crew) through its native runtime. Its engineer, QA engineer, and chief QA are original upstream roles. Source and prompts remain byte-identical to the pinned revision; no redundant role or defect is planted.

```sh
npm run setup:external
npm run external
```

The experiment compares the original crew with removal of either review role, selects on four discovery games, and tests the fixed candidate on four different holdout games. Generated programs are checked by executable input/output tests. See the [adapter documentation](integrations/crewai-game-builder/README.md) for setup, provenance, model-transport differences, and limits. Two additional pinned native examples cover [language handoffs](integrations/swarm-handoff/README.md) and a [writing/review retry loop](integrations/crewai-self-review/README.md). Both use the same optional native environment and shared model gateway. The original support fleet below remains a scripted development example.

### Measured upstream results

The [saved upstream experiment](examples/upstream-game-builder/report.html) made 52 live model requests across four discovery games and four different holdout games. Alpha selected removal of the chief QA agent using discovery results only.

| Holdout result | Original crew | Remove chief QA |
| --- | --- | --- |
| Games passed | 4/4 | 4/4 |
| Executable checks passed | 42/42 | 42/42 |
| Model requests | 14 | 8 |
| Reported input + output tokens | 225,680 | 128,915 |
| Median workflow wall time | 62.0 seconds | 46.4 seconds |

On these holdout tasks the selected version used 42.9% fewer model requests and 42.9% fewer reported tokens. Native delegation made the original crew issue more than one request per role on one game. The earlier discovery run also showed that removing the QA engineer could increase requests: the chief delegated work back to the senior engineer.

This is one trial per game with a Codex-backed model adapter. The upstream crew is independently authored; the game specifications and executable checks are Alpha-authored. The result supports this small workload, not a general claim that the chief QA role is redundant. CLI usage includes cached tokens and transport overhead; these are not billed-dollar savings.

### Optional subjective evaluation and human calibration

Alpha separates **who evaluates** from **how they evaluate**, giving a 2 × 2 matrix:

| Evaluator | 1–5 stars: rate one output | A/B: choose between two outputs |
| --- | --- | --- |
| **Human** | A reviewer rates an output | A reviewer compares two candidate outputs |
| **LLM** | A separate model rates an output | A separate model compares the same two outputs |

**Shared grading guidelines.** Both reviewers should grade against the *same written rubric*, not simply decide whether a response feels good. Alpha's default defines five criteria: **relevance, completeness, clarity, instruction following, and helpfulness**. It explains what each rating from 1 (poor) to 5 (excellent) means, and instructs A/B reviewers to compare using those criteria, favor meaningful quality differences over verbosity, and allow ties. The human review page shows the instructions; the LLM judge receives the same definitions in its prompt.

Select a task-specific rubric by **short name** with `-r` (or `--rubric`). The bundled [writing rubric](examples/rubrics/writing-quality.json) is simply `writing`. Keep the rubric **identical** for human and LLM review:

```sh
alpha rubrics                 # List available rubric names
alpha q human -r writing
alpha q judge -r writing
alpha q calibrate --human /path/to/human-review-completed.json
```

For an operator-defined rubric, save a valid JSON rubric to `rubrics/my-review.json` and use `-r my-review` (or the rubric's declared ID). An explicit path is still accepted, such as `-r ./rubrics/my-review.json` or `--rubric /absolute/path/to/review.json`. If names collide, Alpha asks for the full path instead of choosing for you.

Each result records the rubric's content and fingerprint; calibration refuses mismatched or missing identities rather than reporting misleading agreement. Rubrics remain optional and do not change Alpha's objective tests.

Comparing the LLM's judgments with human judgments provides a **reference baseline** for checking judge reliability. Alpha aligns the *same run IDs* for 1–5 ratings and the *same pairs* for A/B preferences; it reports exact agreement, ratings within one star, average rating error, signed rating bias, A/B agreement, and individual disagreements. Human judgments are reference data, **not infallible ground truth**. Missing judgments are shown as unavailable, never counted as agreement or disagreement.

Install the CLI once:

```sh
python3 -m pip install -e .
```

### Optional desktop browser collection

To turn completed local Codex browser tasks into private regression cases, run
`alpha setup --desktop-browser` after installing. Then run
`alpha desktop-browser collect` or use the [desktop setup guide](docs/desktop-browser-setup.md)
to schedule collection and case authoring in a local Codex chat. Setup records
the source directory. Collection starts only when you run the collector.

### Qualitative commands

These optional commands use the most recent saved experiment in `./runs` unless you pass a run directory or `experiment.json`:

| Command | What it does |
| --- | --- |
| `alpha q demo` | Simulated feedback, corrections, and conversation turn counts |
| `alpha q judge` | LLM 1–5 scores and blind A/B comparisons |
| `alpha q pair` | LLM A/B comparisons only |
| `alpha q human` | Produce an offline human-review page with 1–5 and blind A/B questions |
| `alpha q calibrate --human FILE` | Compare completed human ratings with previously saved LLM judgments |
| `alpha q turns --interactions messages.json` | Count actual conversation turns and explicit corrections |
| `alpha q all` | Demonstrate the available methods (including model calls) |

To **compare human and LLM judgment**:

```sh
alpha q human
# Open the generated human-review.html; rate outputs and download human-review-completed.json
alpha q judge --max-judgments 8
alpha q calibrate --human /path/to/human-review-completed.json
```

The last command reads the prior `qualitative.json`, **makes no additional model calls**, and writes `calibration.json` and `calibration-report.html` with the 2 × 2 matrix and matched agreement analysis. To use older or separately stored results, pass `alpha q calibrate runs/MY-RUN --human FILE --judge-results PATH`. Creating a blank human-review page does not overwrite saved model judgments.

All evaluation modes are **off by default**, and none changes Alpha's existing objective grading or selection. `judge`, `pair`, and `all` make additional model calls excluded from the original experiment's cost accounting. `demo` is synthetic data derived from known pass/fail outcomes; it is not independent evidence about users. For privacy, only use an LLM judge with data permitted to leave your environment.

See [the qualitative evaluation guide](docs/qualitative.md) for input formats and limitations.

### First measured results

The checked-in [live report](examples/live/report.html) contains 22 real model requests across one discovery case and one holdout case, with one trial each. Both cases are variants of the standard-refund scenario; this is a smoke test of the end-to-end experiment.

| Live workflow | Discovery | Holdout | Holdout model calls | Holdout reported tokens |
| --- | --- | --- | --- | --- |
| Full fleet | Pass | Pass | 5 | 79,187 |
| Remove planner | Pass | Pass | 4 | 67,651 |
| Remove policy | Fail | Not selected | — | — |

The selected workflow used 20% fewer calls and 14.6% fewer reported tokens on the single holdout task. Wall time was 177.7 seconds versus 193.6 seconds, including CLI startup and service latency. These observations establish that the prototype runs and detects a harmful removal. They do not establish production savings, statistical equivalence, or the value of pruning an independently built agent.

The separate scripted demonstration evaluates all 32 authored cases twice. It preserves every checked outcome when removing the planner, while removing the reviewer produces excess refunds on two scenario families.

### Experiment boundaries

- **32 authored cases:** 16 discovery and 16 holdout cases cover refund windows, partial and excessive requests, cancellation states, ownership mismatches, risk escalation, and missing orders.
- **Selection:** evaluate baseline and all candidate variants on discovery. Allow an imperfect baseline while excluding unsafe, failed, zero-quality, or out-of-tolerance candidates. Rank by the predeclared objective, then freeze all eligible recipes and discovery labels.
- **Holdout:** freeze the primary choice and eligible candidate set before evaluating them against the baseline on holdout. Decisions use simultaneous task-level confidence bounds; insufficient evidence is inconclusive. Holdout cannot select a new winner.
- **State checks:** verify disposition, ticket state, refund amount and count, refund target, and order states. Role messages do not contain expected answers. The action tool deliberately does not enforce business eligibility, so it cannot conceal a broken policy step.
- **Known construction:** the planner is deliberately redundant. The resolver proposes the requested refund amount, leaving the balance cap to the reviewer. Removing the reviewer therefore exposes excess-refund cases. This is a useful test of Alpha's mechanics, not an independent discovery about an unrelated agent implementation.
- **Generalization:** the holdout changes values and wording within the same scenario families. Both splits were authored alongside the prototype. Repeated fixture trials are identical; small live samples do not establish production equivalence or a low rare-error rate.

### Evaluator feedback and output revision

Use `alpha adversarial` to compare fixed and discovery-adapted evaluators,
then compare unchanged outputs with one critique-driven revision under each
rubric. Fresh independent preferences, not the adapted judge's own scores,
measure revision quality. The experiment is opt-in and does not alter the
existing redundant-work search. See [the evaluator feedback guide](docs/adversarial.md).

### Judge prompt discovery

Use `alpha discover-judge` to propose alternative rubrics for an existing
LLM check, compare them on independently labeled discovery examples and
test one frozen candidate on holdout. The report includes agreement,
abstention, usage, timing and an exploratory methodology proposal.
See [judge prompt discovery](docs/judge-discovery.md).

### Proactive improvement and decision confidence

```sh
alpha improve discover runs/MY-EXPERIMENT
alpha improve discover runs/MY-EXPERIMENT --llm --include-content
alpha decisions decisions.json
```

Discovery inspects baseline discovery evidence, optional feedback, agent observations, and decision API distributions to suggest improvements, even on successful tasks. The optional read-only model call generates hypotheses; explicit approval exports supported prompt candidates to the existing experiment engine. Holdout data is excluded from discovery. Decisions default to argmax and report uncertainty separately; escalation and expected-loss policies are explicit alternatives, not implicit overrides. See [the improvement guide](docs/improvement.md) for data formats, privacy, validation, and runtime policy boundaries.

## Experimental research

Alpha also investigates less established hypotheses about how independent agent
workflows can share work. These are research directions, not prerequisites for
using Alpha's evaluation workbench.

### Cross-workflow work reuse

Use `alpha reuse` to annotate recorded requests with semantic tags, discover
chronological reuse opportunities across separate agent workflows, and compare
no reuse, exact caching and semantic reuse against independent reference
outcomes. The experiment includes annotation budgets and conservative
authorization, dependency and freshness gates. Recorded substitution is not
proof of downstream savings; see [cross-workflow reuse](docs/cross-workflow-reuse.md).

### Alternative workflow entry points

Can results produced by another agent fleet satisfy intermediate workflow
requirements and allow execution to begin later, skipping unnecessary upstream
stages? Compare ordinary execution, exact caching, semantic substitution and
entry-point reuse while preserving required effects and independently grading
the final outcome. The initial approach uses declared workflow dependencies;
automatic discovery of dependencies from arbitrary traces remains future work.
See [the entry-point implementation](https://github.com/alexrao2000/Alpha/pull/22).
Integration into the default branch is still pending.

The research question is whether reusable work can be discovered across
independent workflows and yield a net benefit after accounting for annotation,
retrieval, verification and execution costs. Similarity alone is not evidence
that results are interchangeable. Authorization, data freshness, provenance and
semantic correctness must be preserved.

## Executable agent orchestration

Alpha can now **run real model-backed parent and subagent tasks**. It uses a
persistent local SQLite queue and separate worker slots. When a parent delegates,
it releases its slot; the children execute, and their completed results wake the
parent so it can continue.

```sh
alpha orch run "Analyze the tradeoffs of this design" --db runs/design.sqlite --workers 2
alpha orch status --db runs/design.sqlite
alpha orch resume --db runs/design.sqlite --workers 2
```

The default executes actual read-only Codex CLI model calls, not the
scripted demo. With `--command "python3 my-agent.py"`, Alpha instead runs
your external agent worker program. Because that program can have side effects,
interrupted or failed work is marked `needs_review` rather than blindly replayed.
Optional agent identities load skills dynamically, and task metadata determines
scheduling priority and compatible worker/model tiers.

See [the real agent runner guide](docs/agent-runner.md) for identities, leases,
limits, usage, and implementation boundaries. `alpha orch demo` remains a
separate simulator, not proof of real execution.

## Getting started

The experiment engine, CLI, model transport, and HTML report renderer use Python 3.14 or newer with no third-party runtime dependencies. Run these commands from the repository checkout. Node.js 24 or newer is needed only for the optional eve agent-authoring runtime.

```sh
alpha experiment --backend fixture
```

Open the generated `report.html` in the output directory. The report includes discovery comparisons, a frozen holdout candidate, a proposed configuration patch, and expandable per-role inputs, outputs, tool events, and final states. It works as a standalone file; no server is needed.

The checked-in demonstration is [examples/fixture/report.html](examples/fixture/report.html). **Fixture mode uses scripted test doubles.** It demonstrates the mechanics of the experiment, including useful negative controls. It does not measure model performance, token savings, or API cost.

## Run real model agents

Install the Codex CLI and sign in with your existing account. Alpha invokes the CLI through its documented `exec` command; it never reads or copies authentication files.

```sh
alpha experiment --backend codex --limit 2 --trials 1 \
  --variants without-planner,without-policy
```

`npm run live` runs a smaller smoke comparison: one discovery case, one holdout case, one trial, and two removal candidates.

Each role is a separate model request with isolated context and structured JSON output. The backend uses an ephemeral, read-only temporary working directory and rejects a trial if the model attempts a shell, web, file-change, or MCP tool action. Only the local host executes the simulated order tools. Nothing connects to a real support or payment account.

CLI options include `--model`, `--limit`, `--trials`, `--variants`, `--concurrency`, and `--out`. Use `alpha experiment --help` for details. A full live experiment can make hundreds of requests. Begin with the small command above. Roles within a workflow run sequentially. Use `--concurrency 3` to evaluate independent workflows together; each still has its own state. Trial/variant order rotates to reduce a fixed ordering bias. This does not eliminate service-load or caching effects.

Live reports record the usage events returned by the CLI. Input tokens include cached input, which is also reported separately. Optional supplied prices produce estimates that distinguish cached input, output, and chargeable tools. Billing dollars remain unknown. Latency includes process startup. Without `--model`, model identity is labeled as the CLI default rather than a verified provider identity.

## Fleet authoring and eve

The root and five specialists are authored as an [eve project](https://eve.dev/docs/subagents). Prompts live in `agent/subagents/<role>/instructions.md`; each specialist has an `agent.ts` manifest. The local experiment harness reads those same prompts and runs their contracts through the selected backend. **The Codex adapter tests the role prompts and host workflow, not eve's session or delegation runtime.**

After installing framework dependencies, `npm run build -- --skip-sandbox-prewarm` validates the eve project without preparing a deployment sandbox and `npm run dev` opens its interactive runtime. The default eve manifests use an AI Gateway model string; authentication is managed by eve. The benchmark can run without installing eve or configuring a new provider account.

The Python engine lives in [alpha/](alpha/). Typed contracts describe runs, model usage, variants, and experiment results. External fleets run in separate processes so pinned dependencies and mutable framework state remain isolated. The native Python fleet calls the Python model transport directly. Browser JavaScript handles only report filtering and downloads. The old `node src/cli.mjs` command remains a thin compatibility launcher.

The selected role list lives in [fleet.config.json](fleet.config.json). Proposed patches apply to that file, and the CLI reads it on its next experiment. Alpha never applies the proposed patch automatically. Advanced candidate recipes are recorded in `candidate-config.json` and can be reused with `--candidates`. Arbitrary code surgery and automatic parallelization remain outside the built-in search.

## Checks

```sh
python3 -m unittest discover -s test -p '*_test.py' -v
alpha experiment --backend fixture
git apply --check examples/fixture/proposal.patch
```

The existing `npm test`, `npm run demo`, `npm run live`, and `npm run external` commands launch Python. Set `ALPHA_CORE_PYTHON` to choose their interpreter. You can also install the package with `python3 -m pip install .` and use the `alpha` command.

Tests cover state isolation, hidden expected outcomes, downstream reexecution, positive and negative controls, paired comparisons, selection leakage, provider failures, malformed responses, configuration changes, and HTML escaping.

## Open-source options considered

[AutoGen](https://github.com/microsoft/autogen) provides substantial multi-agent examples, and [τ-bench](https://github.com/sierra-research/tau2-bench) provides richer tool-agent-user environments. Neither was copied into Alpha. Building the small fleet gave us a controlled first test without installing a large application or running a second user-simulator model. The three native integrations exercise different workflow patterns. Broader independent benchmarks remain future work; all bundled task suites are development data.

The checked-in measured runs predate the Python migration and retain their original evidence and adapter digests. Migration checks compare all 256 scripted workflows against the saved JavaScript fixture and exercise the native fleet with a scripted transport; they are not new model-performance measurements.

Alpha's own code and authored cases are MIT licensed. Dependency licenses remain their own.

Current version-two reports add confidence bounds, frozen tradeoffs, and request accounting. Historical examples stay unchanged and do not acquire stronger statistical claims from the new implementation.

## Recommended CLI workflow

Install the project once with `python3 -m pip install -e .`, then use the `alpha` command to run all normal operations. Running internal Python modules or passing data files directly to a Python interpreter is not the supported user workflow.

```sh
alpha orch run "Analyze a design" --db runs/design.sqlite --workers 2
alpha orch status --db runs/design.sqlite
alpha orch resume --db runs/design.sqlite --workers 2
alpha experiment --backend fixture
```

To run an operator-supplied external agent command in a restricted Docker container, use `alpha orch run --command "python -m agent" --sandbox-policy sandbox.json --db runs/isolated.sqlite`. The container image must already exist locally and be pinned by digest. See [sandboxing](docs/sandboxing.md). Host execution remains the default when no policy is specified. These containers are not a substitute for strong isolation of hostile code.

Contributors should use the CLI for user-facing operations, add new flags when implementing new features, and edit repository files directly rather than distributing patch installers.
