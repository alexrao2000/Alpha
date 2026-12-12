# Proactive improvement

Alpha can identify opportunities before a failed evaluation, accumulate evidence across compatible experiments, and propose hypotheses. Discovery is not validation. No agent, skill, or production configuration is changed automatically.

## Discover

```sh
alpha improve discover runs/MY-EXPERIMENT
alpha improve report runs/MY-EXPERIMENT/improvement.json
```

The default local scan examines **baseline discovery runs only**. It reports role work (calls, known tokens, errors), failed outcomes, observed interaction friction, and optional decision diagnostics. Roles that perform substantial work are opportunities to investigate, not evidence of redundancy. A successful run can still reveal improvement opportunities. Fixture evidence is marked scripted.

Provide real interaction records in the existing qualitative format with `--interactions messages.json`. Unlabeled follow-ups are not assumed to be corrections. Synthetic interactions are excluded. Supply additional observations in a JSON list, for example:

```json
[
  {
    "run_key": "[\"discovery\",\"CASE_ID\",0,\"baseline\"]",
    "source": "agent",
    "group": "review",
    "text": "Repeated parsing implementations could be consolidated."
  }
]
```

Use `--observations observations.json` to include these. The operator or agent must explicitly record observations; Alpha does not automatically instrument arbitrary external agents. Each must reference a baseline discovery run. Agent observations are claims to investigate, not verified facts.

For semantic discovery, opt in to bounded excerpts of discovery outputs and conversation messages, plus one additional Codex call:

```sh
alpha improve discover runs/MY-EXPERIMENT --interactions messages.json \
  --observations observations.json --include-content --llm \
  --framework my-reasoning.md --prompts role-prompts.json
```

The optional framework is an operator-authored description of how they identify opportunities. The prompt file is a JSON map of role names to their **current full instructions**. Omit it if only brainstorming is wanted. The model is instructed to look for repeated work, failed assumptions, deterministic alternatives, reusable lessons, unmeasured quality dimensions and uncertainty. It returns structured hypotheses containing evidence references, proposed changes, benefits, risks and validation methods. Speculative hypotheses are allowed but labeled. The model sees at most 100 evidence records and a 100 KB evidence payload; omissions and model usage are recorded. Evidence references are checked for existence, not proof that the claim follows.

This uses the existing read-only Codex backend. Model calls are separate from experiment accounting. Only supply prompts, observations, outputs, and conversations permitted to leave the local environment; excerpts are **not anonymized**. Do not commit real interaction data. Model suggestions must be reviewed for prompt injection, correctness, safety and adapter compatibility.

Save separate snapshots with `--out FILE` and reuse them through repeated `--prior FILE` arguments. Prior evidence must share the baseline, fleet and prompt identity. Identical evidence records from the same experiment are deduplicated. Only import trustworthy local discovery snapshots; Alpha cannot certify provenance of operator-provided JSON. Preserve a copy before replacing the default improvement.json. This is an operator-driven accumulation loop, not a scheduled background service.

## Validate

A model hypothesis can contain a full replacement prompt for a supplied role. Review the proposed text and its original contract before approving its ID. Other changes remain suggestions until translated to executable recipes.

```sh
alpha improve export runs/MY-EXPERIMENT/improvement.json \
  --approve HYPOTHESIS_ID
alpha experiment --backend codex --candidates runs/MY-EXPERIMENT/improvement-candidates.json
```

Use the same fleet or adapter and baseline when running the experiment; select appropriate trials, budgets and independent holdout cases. The existing experiment engine validates adapter capabilities and freezes candidates before holdout. New evaluation criteria and cases are suggestions only; an operator must implement and independently review them. Never recycle a revealed holdout as new independent evidence. No automatic merging, scheduling, or optimization of the discovery framework is implemented.

## Decision API outputs

Record normalized probabilities from any classifier/decision API; no provider-specific credentials or endpoint calls are required. Log the distribution, not just the selected label. Example file `decisions.json`:

```json
[
  {
    "id": "difficulty-1",
    "mode": "categorical",
    "probabilities": {"easy": 0.4, "medium": 0.35, "hard": 0.25},
    "chosen": "easy",
    "correct_option": "medium",
    "source": "observed",
    "decision_type": "difficulty",
    "run_key": "[\"discovery\",\"CASE_ID\",0,\"baseline\"]"
  }
]
```

```sh
alpha decisions decisions.json
alpha improve discover runs/MY-EXPERIMENT --decisions decisions.json
```

The default choice is **argmax** (highest probability; ties use lexicographic order). Uncertainty is separate telemetry: top probability, gap to second place, categorical normalized entropy, and flags for low top probability/small margin/ties. Defaults of 0.6 and 0.15 are illustrative thresholds, not calibrated production policy. Change them with `--min-probability` and `--min-margin` for the decision report. Improvement discovery currently uses the defaults. Low confidence on a successful run can still generate an improvement hypothesis.

Use categorical mode for mutually exclusive difficulty labels. For separate probabilities of success (e.g. three independent alternatives), use `"mode": "independent"`; these estimates need not sum to one. Entropy and multiclass scores are undefined in this mode. For outcomes of an executed choice, record `"chosen"` and `"observed_success": true` or false. The analyzer does not invent counterfactual outcomes for unchosen actions. For categorical records, optional correct labels enable argmax accuracy, Brier scores, log loss, and calibration bins. Predicted probabilities may be poorly calibrated; confidence is not a guarantee. A zero-probability observed class is reported explicitly instead of serializing infinity. The reported calibration bins are descriptive, not statistical certification.

### Explicit alternative runtime policies

For equal-utility actions with valid success estimates, choose the maximum probability. Difficulty routing is different: selecting a more capable model may reduce expensive failures, so experiment with alternative policies **explicitly** rather than treating uncertainty itself as a reason to choose a lower-probability label.

```json
{"tiers": ["easy", "medium", "hard"]}
```

```sh
alpha decisions decisions.json --policy escalate --policy-config tiers.json
```

Escalation moves one tier upward when a flag is raised; the original argmax is retained in the report. For expected loss, provide inference costs and a loss matrix in the same units:

```json
{
  "inference_cost": {"easy": 1, "medium": 2, "hard": 5},
  "error_loss": {
    "easy": {"easy": 0, "medium": 10, "hard": 10},
    "medium": {"easy": 0, "medium": 0, "hard": 10},
    "hard": {"easy": 0, "medium": 0, "hard": 0}
  }
}
```

```sh
alpha decisions decisions.json --policy expected-loss --policy-config losses.json
```

These policies compute deterministic actions and estimated costs; they do not execute a model, reclassify, or measure the counterfactual benefit. Compare actual reruns under each policy using Alpha's existing experiment engine and an adapter implementing the policy. Calibrate thresholds and loss estimates on discovery data, then validate on fresh holdout tasks. The provider-neutral `alpha.decisions.routing_policy` function can be called at runtime by a router or adapter; the existing orchestrator is unchanged.
