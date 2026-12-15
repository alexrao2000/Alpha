# Cross-workflow work reuse

Component ablation asks whether a role is necessary. Cross-workflow reuse asks
whether a turn in a different workflow has already produced information that
can satisfy the present request. The two experiments are independent.

## Run the local smoke experiment

The bundled examples are authored synthetic observations, not live agent
performance. The semantic tags intentionally conflate gross and net revenue
to demonstrate why overlap must be tested rather than trusted.

```sh
alpha reuse discover --turns examples/cross-workflow-reuse/turns.json \
  --index examples/cross-workflow-reuse/index.json --out candidates.json
alpha reuse test --turns examples/cross-workflow-reuse/turns.json \
  --index examples/cross-workflow-reuse/index.json --discovery candidates.json \
  --references examples/cross-workflow-reuse/references.json \
  --partition discovery --out reuse-results.json
```

There are three arms: baseline (no reuse), exact request reuse, and semantic
reuse (including exact matches). Both reuse arms fall back to recomputation
if no eligible source is found. In the synthetic example, exact caching
should save one turn; semantic reuse should find three opportunities but
introduce one incorrect result. No inference or external service is required.

## Normalize existing traces

Export read-only work units from Langfuse, OTLP, or application-specific logs
into a version-one object with a `turns` array. The format is intentionally
explicit; Alpha does not infer authorization or data freshness from model
generated tags. Each turn has:

| Field | Meaning |
| --- | --- |
| id | Unique observation ID |
| flow / run_id | Workflow definition and individual execution ID |
| partition | discovery or holdout; a run cannot cross partitions |
| started_ms / finished_ms / valid_until_ms | Trusted timestamps on a shared clock (e.g. Unix milliseconds) |
| scope_key | Complete authorization/tenant/principal scope, opaque and supplied by the application |
| dependency_key | Exact version of all relevant source data and other changing inputs |
| contract_key | Compatible output contract, prompt/model/tool constraints when material |
| read_only | Explicit eligibility for reuse; false for side effects or unknown safety |
| request | All request-time information necessary to interpret the work |
| output | The artifact produced by the completed turn |
| tokens / elapsed_ms | Optional measured turn usage and latency |

The scope key must reflect actual permissions at both times, not merely the
organization name. Include data revisions, filters, freshness, effective
permissions and other dependencies in trusted keys. If provenance is unknown,
set read_only false. Never export secrets or private content unnecessarily.
This is a conservative research protocol, not an authorization system.
Currently, normalization is performed by the operator or an adapter rather
than inferred automatically from trace rows.

## Semantic annotation and reuse discovery

```sh
alpha reuse annotate --turns turns.json --index index.json \
  --ledger annotation-001.json --model YOUR_PINNED_MODEL \
  --allow-model --max-calls 50 --max-tokens 50000
alpha reuse discover --turns turns.json --index index.json \
  --threshold .6 --out candidates.json
```

The annotation agent receives the request and output contract, never the
completed output of the target or its expected answer. It returns one canonical
operation and semantic tags. An index caches annotations by a versioned,
scope-bound request fingerprint and annotator identity. Repeated inputs can
reuse annotations; subsequent runs can continue filling an existing index
with the same model. Each request is admitted through Alpha's existing
accounting controller. Annotation may transmit sensitive request content;
explicit opt-in is required. Keep the index local.

Candidate discovery is model-free and bounded to 5,000 turns. An earlier
source must have completed before the target started, remain fresh, belong to
a different workflow and execution, share the partition, authorization scope,
dependencies and output contract, and be eligible for read-only reuse. The
exact arm compares requests; the semantic arm adds same-operation tag-set
Jaccard similarity (intersection divided by union). The highest scoring
candidate wins, breaking ties by most recent completion and then ID.
The threshold is explicit. These are hypotheses only, not automatic decisions
to reuse work in production. Partial overlap and artifact composition are not
supported yet.

## Test a frozen policy

Supply a separate private reference document with reference_attested true
and cases containing target_id, unit, and expected. Expected results must
be independently established, not copied from the model under test. Group
related tasks; Alpha additionally groups shared producer runs across arms.
Choose the threshold and annotation configuration on discovery before
testing held-out workflows; the same frozen configuration must be used for
holdout. The runner verifies the frozen report against the input and index
fingerprints. No reference results participate in matching.

```sh
alpha reuse test --turns turns.json --index index.json \
  --discovery candidates.json --references private-references.json \
  --partition holdout --annotation-ledger annotation-001.json \
  --out reuse-results.json
```

The report uses Alpha's existing paired quality assessment, counts reuse hits,
reports correctness regressions and gross potential token savings, and
optionally accounts for annotation usage (supply all relevant ledgers with
repeated --annotation-ledger and optional --prices). The semantic gross less
supplied annotation tokens is a scenario estimate, not net production
savings; missing usage is unknown. Index construction, retrieval, validating
artifacts, downstream execution, and fallback costs must all be measured in
a real workflow. The recorded-substitution mode does not claim latency
savings or certify full workflow quality; it performs one observation per
reference, not artificial repeated trials.

The Python experiment seam also accepts a trusted async
`replay(target_request, replacement)` callback. It receives only request-time
target fields, and either no replacement or a previous artifact. It must
start from clean state, recompute or substitute the artifact, execute
remaining work, and return output, optional tokens and elapsed_ms, and
optional unsafe. Alpha compares final outputs against references separately.
Repeated trials are allowed for live adapters. The callback is trusted
application code, not an arbitrary model-generated program; isolate it
from private grading data and production side effects. Live adapter timing
and cost should include the actual retrieval/validation path. The current
CLI implements recorded substitution only.

Future extensions include automatic trace normalization with trusted access
metadata, embeddings and alternative annotation models, structured scope
and dependency extraction, partial reuse, live adapters for existing Alpha
fleets, and UI integration. Nothing here modifies a production agent or
automatically inserts artifacts into its context.
