# Harness discovery and ablation

Open the Harness tab in `alpha ui`, or use `alpha harness discover --project .` from an application folder. Discovery is read-only and never imports the application. It looks for literal Python graph registrations, candidate workflow functions/decorators and direct local calls. Select a normalized trace snapshot to see observed parent/child spans grouped by name and type. Source candidates can be false positives, and span nesting is not necessarily a data dependency. Dynamic dispatch, coverage gaps, and uninstrumented steps are not automatically resolved.

Discovery also locates project-local `adapter.json` manifests. A manifest supplies the runnable baseline, dataset, independent grader, and the actual role-removal behavior. Alpha can generate leave-one-component-out variants for roles listed in the optional `ablation_roles` array; existing pure single-role-removal variants are recognized automatically. Opt in only when the runner honors ordered subsets and real downstream execution. Unknown or non-bypassable components remain visible but cannot be selected. No production code or trace is rewritten.

An optional `raw_model_variant` names a declared non-baseline variant that the adapter implements as the raw-model comparison using equivalent tools. Alpha cannot infer a fair raw-model configuration merely by deleting every role. The adapter author implements and verifies equivalence.

## Workbench circuit

The Harness tab shows the configured role order as a circuit. Each copper bypass selection generates a separate leave-one-component-out experiment; selecting multiple switches does not remove those roles together. After running, select a component's measured delta to inspect the paired cases. The observed baseline trace graph and discovered source graphs remain separate evidence, not inferred execution dependencies. The circuit scrolls on narrow screens and is operable with the keyboard. Saved experiments reopen on reload in the same browser session.

## Run

```sh
alpha harness run --project . --adapter examples/adapter/adapter.json \
  --limit 2 --trials 2 --concurrency 4 --out ablation.json
```

By default, all supported single-component removals run concurrently with a shared baseline. Use `--roles normalize format` to select a subset and `--include-raw` for a declared raw-model variant. Each run starts from fresh state using the same dataset and grader. The existing experiment engine selects eligible candidates on discovery and freezes them before evaluating holdout. The component table shows discovery pairs, coverage, and any eligible holdout assessment rather than implying that all candidates were validated. Partial experiments and missing pairs are explicit; a reduction in pass rate does not establish why a step matters.

Trusted adapter code runs locally. Never point a replay adapter at production resources. Live adapters require explicit permission, a pinned model, and bounded request and time budgets. Scripted fixtures measure mechanics, not actual model quality or billing. Use `--prices prices.json` to supply model input, cached-input and output rates in USD per million tokens; absent or incomplete usage and prices produce unavailable estimates, not zero dollars. Results are saved in local workbench SQLite or a CLI JSON export. Nothing is deployed automatically.

Interactions between steps are not inferred by a single-removal experiment. Add explicit combined variants to the existing experiment engine to study combinations. Source/telemetry discovery identifies possible components; an execution adapter is still required for real counterfactual tests.

To run the optional browser regression check, install Playwright and its Chromium
browser in a development environment, then start a fresh workbench:

```sh
alpha ui --source-only --no-browser --port 8767 --db /tmp/alpha-circuit-check.sqlite
# In a second terminal:
python test/harness_browser.py --url http://127.0.0.1:8767/
python test/workbench_browser.py --url http://127.0.0.1:8767/
```

Use a new database path for each test run. Add `--screenshots DIRECTORY` to capture
desktop, phone, and dark-mode circuit views or each populated evaluation workspace. The circuit replay uses the scripted support fixture; the workbench replay loads synthetic observations, creates and compares test runs, and exercises the labeled discovery and holdout example. Both check responsive geometry; the circuit replay also measures loading and result transitions.
