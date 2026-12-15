# Discovering alternative workflow entry points

Ordinary caching substitutes a previously computed result for one operation.
An entry-point experiment asks whether that result also lets the application
skip the operation's now-unnecessary predecessors. Alpha discovers a candidate
execution frontier automatically from a declared dependency graph and
chronologically eligible artifacts, then executes and grades the remaining
workflow using its normal experiment engine.

## Try the synthetic example

From an installed Alpha checkout:

```sh
python examples/workflow-entry/prepare.py
alpha experiment --adapter examples/workflow-entry/adapter.json --backend fixture
```

The preparation script generates local, git-ignored synthetic history, targets,
annotations, reference outcomes, frozen plans and adapter cases. It intentionally
refuses to overwrite them. The workflow loads a ledger, aggregates monthly
revenue, and forecasts a result. An earlier reporting workflow may already
have the monthly totals. The fixture includes a gross-versus-net false match:
semantic reuse can save stages while producing the wrong final answer. This
is a scripted fault probe, not evidence of production model savings.

## Describe historical work and prospective targets

Use the same normalized history format and semantic index as
[cross-workflow reuse](cross-workflow-reuse.md). Historical outputs must be
actually available before the target begins. The target manifest describes
request-time facts, not completed target traces or future outputs:

```json
{
  "version": 1,
  "targets": [
    {
      "id": "forecast-run-1",
      "flow": "forecast",
      "partition": "discovery",
      "scope_key": "tenant/principal",
      "started_ms": 1000,
      "input": {"quarter": "Q3"},
      "stages": [
        {"id":"fetch","parents":[],"request":"load Q3 ledger",
         "dependency_key":"ledger-v1","contract_key":"ledger-v1",
         "read_only":true,"must_run":false},
        {"id":"aggregate","parents":["fetch"],"request":"monthly Q3 totals",
         "dependency_key":"ledger-v1","contract_key":"monthly-v1",
         "read_only":true,"must_run":false},
        {"id":"forecast","parents":["aggregate"],"request":"forecast Q4",
         "dependency_key":"ledger-v1","contract_key":"forecast-v1",
         "read_only":true,"must_run":true}
      ]
    }
  ]
}
```

The stages form a directed acyclic graph in topological order. Each edge is a
required input dependency. The application supplies trustworthy authorization,
dependency versions and output contracts; semantic tags alone cannot establish
these. Every dependency, safety check and external effect must be declared.
Stages with read_only false or must_run true are always executed; so are all
terminal output stages. Mark unknown or necessary checks as mandatory.
An input-dependent stage whose prospective request cannot be established
before the workflow starts must not be represented as an eligible match.
Historical source and target run IDs are disjoint. Discovery and holdout do
not share producer runs. The combined history and prospective stage manifest
inherits the 5,000-turn bound of cross-workflow reuse.

Generate prospective stage requests and annotate using the existing cached
annotation command, if needed:

```sh
alpha reuse entry-requests --history history.json --targets targets.json --out requests.json
alpha reuse annotate --turns requests.json --index index.json --ledger annotation.json \
  --allow-model --model YOUR_PINNED_MODEL --max-calls 50
alpha reuse entry-points --history history.json --targets targets.json \
  --index index.json --threshold .6 --out entries.json
```

The prospective requests have null outputs, and cannot be reused as historical
sources. Annotation is opt-in; discovery itself requires no inference.
Without an index, exact matching still works. Authorization, dependency,
contract, expiration, chronology and distinct-flow gates are inherited
from the reuse engine. The report contains source IDs and similarities,
not artifact values or expected outcomes.

## Compare five frozen strategies

| Arm | Execution |
| --- | --- |
| baseline | Execute the full original graph. |
| exact-step | Substitute exact matches while visiting every stage. |
| semantic-step | Also allow semantic matches while visiting every stage. |
| exact-entry | Cut dependency branches using exact matches. |
| semantic-entry | Also cut branches using semantic matches. |

In the entry arms Alpha traverses backward from every required output and
mandatory stage. A matching artifact satisfies that stage's output boundary
and removes only predecessors no other required branch needs. This permits
multiple entry points into a branched workflow. The algorithm is a greedy
backward graph cut using the best per-stage match, not a global cost optimizer
or a proof that the artifact contains sufficient information. When no eligible
artifact is found the original work is performed.

Select thresholds and annotation configuration on discovery before opening
holdout outcomes. Supply independent references as
`{"reference_attested":true,"cases":[{"target_id":"forecast-run-1","unit":"task-family-1","expected":{"forecast":65}}]}`.
The expected data is an adapter-specific final-outcome reference. Cases
sharing producer runs are grouped conservatively across all arms.

```sh
alpha reuse entry-cases --history history.json --targets targets.json \
  --index index.json --discovery entries.json --references private-references.json \
  --out cases.json
alpha experiment --adapter adapter.json --backend codex --model YOUR_PINNED_MODEL \
  --max-calls 100 --trials 2
```

The case compiler rechecks the frozen report and input fingerprints, attaches
only selected historical artifacts, and stores expected outcomes separately
in the standard adapter case. Create a trusted adapter using the sample
manifest, worker and grader as a template. Its variants use the opt-in
parameters capability and a strategy setting. In the worker,
`run_plan(case_input, strategy, execute_stage)` supplies the stage contract,
only its required parent outputs, and the initial input to a fresh stage
callback. No expected outcomes or other cached artifacts enter that
callback. The trusted worker itself receives the compiled case including
candidate artifacts, so it must not bypass the callback's data boundary.
Baseline stages are always recomputed. The separate grader checks actual
final outputs and any required effects. Record actual calls through the
existing model gateway and tool events; use the experiment engine's budget,
paired comparisons, holdout and uncertainty reporting. The example reports
executed, injected and skipped stages and grades final outcomes rather than
assuming a saved step is beneficial. Annotation, indexing and validation
costs need to be amortized separately when assessing net savings.

## Limits

Alpha does not yet infer reliable dependency graphs from arbitrary agent
traces, synthesize mappings between incompatible state schemas, compose
partial artifacts into a new state, resume opaque provider sessions, or
automatically adopt entry points in production. The explicit graph contract
lets us test the economic and quality hypothesis first without building a
speculative workflow rewriting system. The live application adapter must
implement actual stage execution and independent final-state checks.
