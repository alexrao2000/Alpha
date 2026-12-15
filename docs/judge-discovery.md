# Judge prompt discovery

Alpha's existing workbench can draft a first methodology from application
evidence. Judge prompt discovery explores alternatives to a particular LLM
check in that methodology, without changing the requirement being evaluated.

Run against independently labeled observations:

```sh
alpha discover-judge --plan plan.json --check revenue-accuracy \
  --cases references.json --out judge-search.json --candidates 3 --max-calls 100
```

Choose a model with `--model`. Optionally supply an independently established
requirement or specification using `--requirements requirements.txt`. Do not
put holdout examples, reference labels, or secrets in that file. The command
uses the existing read-only Codex backend and sends selected observation
content to that provider; run it only on data permitted to leave the local
environment.

## Input contract

Use the same snapshot and reference-label format as Improve Tests. The
labels must apply to the **selected criterion**, not overall application
quality. For objective checks, establish correctness independently. For
subjective checks, collect independent human judgments; omit uncertain
or unresolved cases rather than converting disagreement into a false label.

```json
{
  "reference_attested": true,
  "discovery": {
    "snapshot": {"rows": [
      {"id": "d1", "input": "Compute 2 + 2", "output": "4"},
      {"id": "d2", "input": "Compute 2 + 3", "output": "6"}
    ]},
    "labels": [
      {"observation_id": "d1", "problem": false, "unit": "addition-1"},
      {"observation_id": "d2", "problem": true, "unit": "addition-2"}
    ]
  },
  "holdout": {
    "snapshot": {"rows": [
      {"id": "h1", "input": "Compute 3 * 4", "output": "12"},
      {"id": "h2", "input": "Compute 5 * 2", "output": "11"}
    ]},
    "labels": [
      {"observation_id": "h1", "problem": false, "unit": "multiply-1"},
      {"observation_id": "h2", "problem": true, "unit": "multiply-2"}
    ]
  }
}
```

The example illustrates the format, not sufficient independent validation.
Each split must contain both acceptable and problematic cases and match the
check and methodology scope. Related examples must share a task-unit ID.
Overlapping observation, trace, session, task-unit or identical visible
evidence across splits is rejected. Semantic overlap still needs review.

## Experiment

1. Run the original rubric on discovery observations.
2. Generate two to five alternative rubrics from the requirement, discovery
   labels and original judge errors. Each includes a hypothesis explaining
   why it might work better.
3. Compare candidates using the same judge model and evidence. Abstentions
   count against recall and specificity. A candidate must improve balanced
   accuracy without reducing recall, specificity or coverage.
4. Freeze the best eligible candidate by its fingerprint. If none qualifies,
   return no candidate without running holdout judgments.
5. Evaluate the baseline and the single frozen candidate against fresh
   holdout labels. Do not select another candidate using those results.

The budget is at most 1 + (C + 1)D + 2H requests, where C is candidate
count and D/H are observation counts. This includes the drafting call.
The report contains per-arm verdicts, prompt hypotheses, measured timing,
reported usage and an editable proposed methodology. That proposal is
exploratory, not automatically adopted. All measurements are descriptive
and may be correlated within task units. Use fresh holdout groups in every
subsequent search; the standalone CLI does not track prior holdout use.

## Related experiments

The existing [adaptive evaluator experiment](adversarial.md) investigates
whether an adjusted evaluator helps a generator revise its output. That
measures practical contribution, whereas judge prompt discovery measures
agreement with independent references. Keep those results distinct.

Future work: compare rating and pairwise prompts on appropriate references,
consolidate multiple judges, evaluate evidence modality and model choice,
and add a persisted workbench search with explicit holdout reservation.
