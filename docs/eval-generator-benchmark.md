# Evaluation-generator benchmark

Alpha's application experiments measure the value of agent components. This
benchmark measures a different target: how well an evaluation generator
discovers runnable checks for applications it has not evaluated before.

## Run the replay benchmark

From a source checkout:

```sh
alpha benchmark-eval-generator \
  --manifest examples/eval-generator-benchmark/manifest.json \
  --references examples/eval-generator-benchmark/references.json \
  --out runs/eval-generator-smoke
```

The bundled synthetic calculator is a smoke test, not independent evidence
of performance. Its historical-style cases contain both a wrong output type
and a plausible but numerically wrong answer. A shape check should detect
the first but not necessarily the second.

For an explicitly budgeted model comparison:

```sh
alpha benchmark-eval-generator \
  --manifest manifest.json --references private-references.json \
  --arms alpha-local raw-llm alpha-semantic --allow-model \
  --max-calls 40 --max-tokens 40000 --out runs/eval-generator-comparison
```

The call cap includes generation and judge requests and applies independently
to each project/model arm. The report states the total upper bound before
starting model work. The existing accounting controller writes an attempt
ledger before calls, separates generation and evaluation usage, and can
estimate costs given `--prices` in Alpha's existing price format. Tokens
are observed after requests and may overshoot on the last request. No model
calls occur in the default alpha-local arm. A frozen suite exceeding the
remaining request budget or the existing 50-call per-methodology limit
runs only its local checks and explicitly records unavailable model checks.

## Data and experiment contracts

The manifest is version 1, with a projects list. Every project has an ID,
family ID, industry, task difficulty, evaluation difficulty, partition
(development or holdout), discovery snapshot and evaluation snapshot.
Use Alpha's existing observation rows. In this first tier one independently
labeled observation is the scoring unit; related observations share a private
task-unit ID. Run-level, multi-observation and multimodal grading are future
extensions.

The separate private reference file contains an explicit independence
attestation and a mapping from project IDs to labels in the existing
reference_set format, with optional failure_mode. Every evaluation row
needs a label, and both acceptable and problematic examples are required.
Use verified outcomes, not verdicts from the generated evals. Keep all
related versions of a repository in the same project-family partition.
Do not include hidden labels, known bug IDs, future fixes, or answers in
discovery metadata or other generator-visible data. IDs and exact visible
evidence are checked for overlap between snapshots; semantic leakage and
shared project ancestry still require curator review.

The generator callback receives only a copied discovery snapshot and a
metered backend. Built-in experiment arms reuse the same components that
the workbench uses:

- alpha-local: automatic operation-level deterministic checks.
- raw-llm: a single generic methodology drafting call via suggest_plan.
- alpha-semantic: local auto-discovery plus the existing semantic suite.

All arms use the same evaluation snapshot, and each generates once per
project rather than once per agent state. The validated methodology suite is
fingerprinted and saved before judge calls. Execution uses run_methodology,
including its existing input bounds, scope matching, structured verdicts and
model safety instructions. The benchmark runner does not clone or execute
target code. A trusted Python generator callback can implement additional
arms' behavior for controlled ablations without replacing the grader;
arbitrary generated programs are not executed.

The private reference labels never enter generator or judge prompts in this
runner. This is a data-flow boundary, not a hardened security sandbox for
untrusted Python callbacks or a model with filesystem access. Keep hidden
grader data inaccessible to any external agent. Alpha's existing read-only
model backend can still read files permitted by its environment; strict
blind benchmarks should use an isolated worker with no private mounts.

## Reporting

The benchmark preserves per-project frozen plans, their execution results,
independent grades, and generation/evaluation costs. Report recall,
specificity, false alarms, abstention/coverage, balanced accuracy,
failure-mode recall, and project-macro scores grouped by industry, task
difficulty and evaluation difficulty. Unknown or missing checks never
become a pass. Uncertainty signals remain separate from correctness.
A failed generator contributes zero to the all-project aggregate rather
than being silently dropped. Inspect incomplete runs and scored-only
results alongside the all-project score.

Generated suite scores do not establish statistical significance, and
multiple observations in one task may be correlated. For repeated
experiments, keep model/configuration, task data and budgets fixed; use
independent project families and reserve fresh holdout projects for final
comparisons. The report records data hashes but does not yet enforce
holdout reuse across independent invocations. Recorded evidence can be
replayed without paying for fresh target-agent inference; evaluator
inference is not cached in this first version.

## Next tiers

1. Extend existing trusted revision_replay drivers to export observation
   snapshots and independently verified outcomes. Reconstruct pinned
   buggy and fixed revisions in isolated, network-restricted environments,
   verify failures independently, then freeze and replay their observations.
   Do not run arbitrary upstream code with production credentials.
2. Add a separate isolated generator-worker adapter for full source and
   telemetry discovery, with private references mounted only in the grader.
3. Add whole-run outcomes, subjective references and modality-specific
   evidence adapters; compare practical contribution separately.
4. Add checkpoint/resume and content-addressed caching of model judgments,
   paired repetitions, and project-level statistical comparison using the
   existing evaluation policy machinery.

See [candidate projects](benchmark-candidates.md) for leads, not validated
benchmark cases. Public examples of fixes listed there must not be treated
as hidden holdout labels.
