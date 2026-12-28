# Commands start or explicitly resume reproducible experiments. Checkpoints and
# append-only traces remain local; no candidate or proposed patch is auto-applied.

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import signal as signals
from subprocess import TimeoutExpired
import sys

from .adapters import load_adapter
from .backends import CodexBackend, FixtureBackend
from .contracts import JSON, compact_json
from .engine import experiment, summarize, timestamp
from .evaluation import ValidationPolicy
from .accounting import BudgetPolicy
from .case_report import render_cases_only
from .report import render_report
from .transformations import expanded_variants, validate_variants
from .qualitative import CodexJudge, evaluate, human_review_template, calibrate_saved
from .human_review import render_human_review
from .rubrics import load_rubric, available_rubrics
from .orchestration import demo as orchestration_demo
from .worker_runtime import RunStore, load_identities, run_workers


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog='alpha', description='Measure the value of each agent step.')
    commands = result.add_subparsers(dest='command')
    commands.add_parser('help')
    setup = commands.add_parser('setup', help='Configure optional local workflows')
    setup.add_argument('--desktop-browser', action='store_true', required=True,
                       help='Enable private collection of completed local Codex browser tasks')
    setup.add_argument('--sessions-dir', type=Path, help='Override the local Codex session directory')
    desktop = commands.add_parser('desktop-browser', help='Collect and test local browser workflows')
    for command in (setup, desktop):
        command.add_argument('--data-dir', type=Path, default=Path.home() / '.alpha' / 'desktop-browser',
                             help='Private storage directory (default ~/.alpha/desktop-browser)')
    operations = desktop.add_subparsers(dest='operation', required=True)
    operations.add_parser('collect', help='Scan local sessions for new completed browser turns')
    operations.add_parser('pending', help='List turns awaiting a decision')
    submit = operations.add_parser('submit', help='Validate and save a synthetic case decision')
    submit.add_argument('decision', type=Path)
    operations.add_parser('check', help='Rebuild and test all scripted cases')
    operations.add_parser('retain', help='Remove processed capture copies older than 30 days')
    ui = commands.add_parser('ui', help='Open the local evaluation workbench in your browser')
    ui.add_argument('--port', type=int, default=8765)
    ui.add_argument('--db', type=Path, help='Local database; defaults to a separate workspace for each trace source')
    discovery = ui.add_mutually_exclusive_group()
    discovery.add_argument('--no-auto-discover', action='store_true', help='Do not import or construct evaluations at startup')
    discovery.add_argument('--source-only', action='store_true', help='Inspect source and tests without using telemetry')
    discovery.add_argument('--otel-file', type=Path, help='Discover from a local metadata-only OTLP JSON or JSONL file')
    ui.add_argument('--metadata-only', action='store_true', help='Do not capture input/output/metadata in automatic discovery')
    ui.add_argument('--startup-ai', action='store_true', help='Allow one optional semantic drafting call with sampled project content')
    ui.add_argument('--startup-days', type=int, default=30)
    ui.add_argument('--startup-limit', type=int, default=100)
    ui.add_argument('--model', help='Pin the Codex model used for optional drafting and judging')
    ui.add_argument('--no-browser', action='store_true')
    harness = commands.add_parser('harness', help='Discover and replay harness component ablations')
    hc = harness.add_subparsers(dest='harness_command', required=True)
    hd = hc.add_parser('discover', help='Inspect source registrations, adapters and optional trace nesting')
    hd.add_argument('--project', type=Path, default=Path.cwd())
    hd.add_argument('--snapshot', type=Path, help='Normalized observation snapshot')
    hr = hc.add_parser('run', help='Run paired fresh-state experiments')
    hr.add_argument('--project', type=Path, default=Path.cwd())
    hr.add_argument('--adapter', default='support', help='support or project-relative adapter.json')
    hr.add_argument('--roles', nargs='+', help='Components to remove individually; default all supported')
    hr.add_argument('--include-raw', action='store_true')
    hr.add_argument('--trials', type=int, default=1)
    hr.add_argument('--limit', type=int, default=5)
    hr.add_argument('--concurrency', type=int, default=4)
    hr.add_argument('--model')
    hr.add_argument('--allow-live', action='store_true')
    hr.add_argument('--max-calls', type=int, default=100)
    hr.add_argument('--deadline', type=int, default=300)
    hr.add_argument('--prices', type=Path)
    hr.add_argument('--out', type=Path, required=True)
    init = commands.add_parser('init', help='Inspect project evidence and suggest an evaluation plan')
    init.add_argument('--project', type=Path, default=Path.cwd())
    init_source = init.add_mutually_exclusive_group()
    init_source.add_argument('--otel-file', type=Path)
    init_source.add_argument('--source-only', action='store_true')
    init.add_argument('--out', type=Path, help='Save the inspection as JSON')
    init.add_argument('--http-fixtures', type=Path, help='Save runnable cases from explicit OpenAPI GET contracts')
    init.add_argument('--langfuse-patch', type=Path, help='Draft a reviewable Python OpenAI instrumentation patch')
    check = commands.add_parser('check', help='Run an existing test explicitly in a trusted project')
    check.add_argument('file', type=Path)
    check.add_argument('--project', type=Path, default=Path.cwd())
    check.add_argument('--name', help='Exact case name for Node tests')
    check.add_argument('--timeout', type=int, default=120)
    browser_har = commands.add_parser('import-browser-har', help='Inspect a local browser HAR for recoverable trace evidence')
    browser_har.add_argument('file', type=Path)
    browser_har.add_argument('--out', type=Path, required=True, help='New output directory')
    browser_har.add_argument('--include-content', action='store_true', help='Save captured evidence and screenshots locally')
    browser_evals = commands.add_parser('browser-evals', help='Draft synthetic browser cases from a HAR or dedicated inbox')
    browser_evals.add_argument('source', type=Path)
    browser_evals.add_argument('--out', type=Path, required=True)
    receiver = commands.add_parser('receive-otlp', help='Receive metadata-only OTLP/HTTP JSON on localhost')
    receiver.add_argument('--out', type=Path, required=True)
    receiver.add_argument('--port', type=int, default=4318)
    probes = commands.add_parser('test-evaluator', help='Measure which authored synthetic faults a methodology detects')
    probes.add_argument('--plan', type=Path, required=True)
    probes.add_argument('--fixtures', type=Path, required=True)
    reuse = commands.add_parser('reuse', help='Discover and test reusable work across agent workflows')
    reuse_commands = reuse.add_subparsers(dest='reuse_command', required=True)
    annotate = reuse_commands.add_parser('annotate', help='Build a cached semantic index of requests')
    annotate.add_argument('--turns', type=Path, required=True)
    annotate.add_argument('--index', type=Path, required=True)
    annotate.add_argument('--ledger', type=Path, required=True)
    annotate.add_argument('--model', required=True)
    annotate.add_argument('--allow-model', action='store_true')
    annotate.add_argument('--max-calls', type=int, required=True)
    annotate.add_argument('--max-tokens', type=int)
    annotate.add_argument('--prices', type=Path)
    reuse_discovery = reuse_commands.add_parser('discover', help='Find chronological exact and semantic reuse candidates')
    reuse_discovery.add_argument('--turns', type=Path, required=True)
    reuse_discovery.add_argument('--index', type=Path)
    reuse_discovery.add_argument('--threshold', type=float, default=.6)
    reuse_discovery.add_argument('--out', type=Path, required=True)
    reuse_replay = reuse_commands.add_parser('test', help='Compare frozen candidates against independent recorded outcomes')
    reuse_replay.add_argument('--turns', type=Path, required=True)
    reuse_replay.add_argument('--index', type=Path)
    reuse_replay.add_argument('--discovery', type=Path, required=True)
    reuse_replay.add_argument('--references', type=Path, required=True)
    reuse_replay.add_argument('--annotation-ledger', type=Path, action='append', default=[], help='Include annotation request costs from previous indexing runs')
    reuse_replay.add_argument('--prices', type=Path)
    reuse_replay.add_argument('--partition', choices=('discovery', 'holdout'), default='holdout')
    reuse_replay.add_argument('--out', type=Path, required=True)
    judge_search = commands.add_parser('discover-judge', help='Discover and compare judge prompts using independent reference labels')
    judge_search.add_argument('--plan', type=Path, required=True)
    judge_search.add_argument('--check', required=True, help='Existing LLM check ID')
    judge_search.add_argument('--cases', type=Path, required=True)
    judge_search.add_argument('--requirements', type=Path, help='Optional trusted criterion requirements as text')
    judge_search.add_argument('--candidates', type=int, default=3)
    judge_search.add_argument('--max-calls', type=int, default=100)
    judge_search.add_argument('--model')
    judge_search.add_argument('--out', type=Path, required=True)
    meta_plan = commands.add_parser('meta-plan', help='Recommend how to validate each evaluator and measure its contribution')
    meta_plan.add_argument('--plan', type=Path, required=True)
    meta_plan.add_argument('--references', type=Path, help='Optional per-check reference descriptions and evidence types')
    replay = commands.add_parser('replay-change', help='Compare a Git candidate with its frozen baseline')
    replay.add_argument('--project', type=Path, default=Path.cwd())
    replay.add_argument('--baseline', required=True)
    replay.add_argument('--candidate', required=True)
    replay.add_argument('--cases', type=Path, required=True)
    replay.add_argument('--driver', type=Path, required=True)
    replay.add_argument('--out', type=Path, required=True)
    replay.add_argument('--trials', type=int, default=2)
    replay.add_argument('--timeout', type=int, default=30)
    replay.add_argument('--min-units', type=int, default=20)
    http = commands.add_parser('check-http', help='Grade authored workflows against a local test server')
    http.add_argument('--origin', required=True)
    http.add_argument('--cases', type=Path, required=True)
    adversarial = commands.add_parser('adversarial', help='Experiment with adaptive evaluators and generator revisions')
    adversarial.add_argument('--cases', type=Path, required=True, help='Independent labeled preference pairs')
    adversarial.add_argument('--out', type=Path, required=True, help='New output directory')
    adversarial.add_argument('-r', '--rubric')
    adversarial.add_argument('--model', help='Pin the Codex model')
    adversarial.add_argument('--max-calls', type=int, default=48)
    adversarial.add_argument('--no-revision', action='store_true', help='Compare only fixed and adaptive judges')
    review = commands.add_parser('adversarial-review', help='Score independent reviews of generated revisions')
    review.add_argument('report', type=Path)
    review.add_argument('reviews', type=Path)
    commands.add_parser('adapters', help='List bundled fleets and the user adapter entry point')
    commands.add_parser('rubrics', help='List bundled and operator-defined grading rubric names')
    orch = commands.add_parser('orch', help='Run live agent tasks with durable worker scheduling (or demo)')
    orch.add_argument('mode', choices=('demo', 'run', 'resume', 'status', 'resolve', 'depends'))
    orch.add_argument('task', nargs='?', help='Task prompt for run, or task ID for resolve')
    orch.add_argument('--scenario', choices=('all', 'starvation', 'cycles', 'routing', 'side-effects', 'skills', 'limits'),
                      default='all', help='Which orchestration failure mode to demonstrate')
    orch.add_argument('--out', type=Path, help='Write the full JSON trace to this path')
    orch.add_argument('--verbose', action='store_true', help='Print task details or demo events')
    orch.add_argument('--db', type=Path, help='SQLite state path (required for resume/status)')
    orch.add_argument('--agents', type=Path, help='Identity JSON with per-agent instructions and skill paths')
    orch.add_argument('--command', dest='agent_command', help='External agent command reading JSON on stdin and writing JSON on stdout')
    orch.add_argument('--sandbox-policy', type=Path, help='JSON Docker isolation policy for external agent commands')
    orch.add_argument('--read-only-command', action='store_true',
                      help='Assert that the external command cannot have side effects; enables safe retries')
    orch.add_argument('--decision', choices=('done', 'failed', 'retry'), help='Resolution for a needs_review task')
    orch.add_argument('--result', help='Confirmed result text when resolving an uncertain task as done')
    orch.add_argument('--identity', help='Root agent identity; defaults to general or the first configured')
    orch.add_argument('--workers', type=int, default=2, help='Concurrent real agent calls')
    orch.add_argument('--tiers', help='Comma-separated worker capacities: small,medium,large')
    orch.add_argument('--model', help='Model to use for all task sizes (default: Codex CLI default)')
    orch.add_argument('--model-small')
    orch.add_argument('--model-medium')
    orch.add_argument('--model-large')
    orch.add_argument('--lease', type=float, default=120, help='Claim lease duration in seconds')
    orch.add_argument('--max-depth', type=int, default=3)
    orch.add_argument('--max-children', type=int, default=4)
    orch.add_argument('--max-tasks', type=int, default=40)
    orch.add_argument('--max-rounds', type=int, default=2)
    orch.add_argument('--max-attempts', type=int, default=2)
    orch.add_argument('--max-descendants', type=int, help='Optional maximum descendants of any task')
    orch.add_argument('--max-dependency-depth', type=int, help='Optional longest dependency chain')
    orch.add_argument('--allow-dependency-links', action='store_true', help='Allow operator-created cross-task prerequisites')
    orch.add_argument('--prerequisite', help='Prerequisite task ID for orch depends')
    orch.add_argument('--max-calls', type=int, help='Optional maximum model/command attempts')
    orch.add_argument('--max-tokens', type=int, help='Optional reported token budget')
    orch.add_argument('--max-cost-usd', type=float, help='Optional estimated USD budget')
    orch.add_argument('--prices', type=Path, help='JSON model pricing table (USD per million tokens)')
    run = commands.add_parser('experiment')
    run.add_argument('--backend', choices=('fixture', 'codex'))
    run.add_argument('--fleet', help='support, crewai-game-builder, swarm-handoff, or crewai-self-review')
    run.add_argument('--adapter', type=Path, help='User-supplied adapter.json')
    run.add_argument('--limit', type=int)
    run.add_argument('--trials', type=int)
    run.add_argument('--concurrency', type=int)
    run.add_argument('--variants', help='Comma-separated candidate IDs; baseline is always included')
    run.add_argument('--search', choices=('removal', 'expanded'))
    run.add_argument('--candidate-model', help='Explicit alternative model for a model-routing candidate')
    run.add_argument('--candidates', type=Path, help='JSON list of baseline and arbitrary candidate recipes')
    run.add_argument('--model', help='Pin this for resumable live experiments')
    run.add_argument('--prices', type=Path, help='Per-model input/cached_input/output USD estimates per million tokens')
    run.add_argument('--objective', choices=('tokens', 'estimated-cost', 'latency'))
    run.add_argument('--confidence', type=float)
    run.add_argument('--max-regression-rate', type=float)
    run.add_argument('--min-cases', type=int)
    run.add_argument('--min-trials', type=int)
    run.add_argument('--minimum-quality', type=float)
    run.add_argument('--max-calls', type=int)
    run.add_argument('--max-tokens', type=int, help='Stop new requests after observed tokens reach this threshold; in-flight calls can overshoot')
    run.add_argument('--deadline', type=float, help='Total active experiment seconds, including resumed execution')
    run.add_argument('--resume', type=Path, help='Existing run directory; only budget increases are permitted')
    run.add_argument('--out', type=Path)
    report = commands.add_parser('report')
    report.add_argument('path', type=Path)
    report.add_argument('--out', type=Path)
    report.add_argument('--cases-only', action='store_true', help='Render only the side-by-side case comparison')
    qualitative = commands.add_parser('qualitative', help='Run opt-in, post-hoc quality evaluations over a saved experiment')
    qualitative.add_argument('path', type=Path, help='Existing experiment.json')
    qualitative.add_argument('--out', type=Path, help='Output directory (default: experiment directory)')
    qualitative.add_argument('--candidate', help='Candidate variant to compare; defaults to saved selection')
    qualitative.add_argument('--turn-count', action='store_true', help='Count observed user and assistant conversation turns')
    qualitative.add_argument('--feedback', action='store_true', help='Summarize observed satisfaction, corrections, and follow-ups')
    qualitative.add_argument('--interactions', type=Path, help='JSON with observed per-run conversation messages and feedback')
    qualitative.add_argument('--simulate-feedback', action='store_true', help='Tautological scripted example; not empirical user feedback')
    qualitative.add_argument('--human-template', action='store_true', help='Write a blank human scoring and comparison template')
    qualitative.add_argument('--human', type=Path, help='Filled-in human review JSON')
    qualitative.add_argument('--llm-judge', action='store_true', help='Ask a model to score individual holdout outputs')
    qualitative.add_argument('--pairwise', action='store_true', help='Blindly compare candidate and baseline holdout outputs')
    qualitative.add_argument('--judge-model', help='Explicit Codex model; without it uses CLI default')
    qualitative.add_argument('-r', '--rubric', help='Rubric name (e.g. writing), ID, or JSON file path')
    qualitative.add_argument('--max-judgments', type=int, default=12, help='Maximum additional model calls, shared between judge methods')
    quick = commands.add_parser('q', help='Shortcuts for optional evaluations of the latest saved run')
    quick.add_argument('mode', choices=('demo', 'judge', 'pair', 'human', 'turns', 'all', 'calibrate'),
                       help='demo=synthetic feedback, judge=LLM scores+pairwise, pair=pairwise only, human=review template, turns=real conversations, all=all demos')
    quick.add_argument('path', type=Path, nargs='?', help='Experiment JSON or run directory (default: latest in ./runs)')
    quick.add_argument('--out', type=Path, help='Destination for qualitative files (default: run directory)')
    quick.add_argument('--candidate', help='Override the selected candidate')
    quick.add_argument('--interactions', type=Path, help='Observed conversation/feedback records for turns or all')
    quick.add_argument('--human', type=Path, help='Completed human-review JSON for human or all')
    quick.add_argument('--judge-results', type=Path, help='Previously saved qualitative.json containing LLM judgments (calibrate only)')
    quick.add_argument('--judge-model', help='Codex judge model; defaults to the current CLI model')
    quick.add_argument('-r', '--rubric', help='Rubric name (e.g. writing), ID, or JSON file path')
    quick.add_argument('--max-judgments', type=int, default=12, help='Cap on additional LLM judging calls')
    improve = commands.add_parser('improve', help='Discover agent improvement hypotheses and export reviewed candidates')
    improve.add_argument('mode', choices=('discover', 'export', 'report'))
    improve.add_argument('path', type=Path, nargs='?', help='Experiment directory/JSON for discover; improvement JSON otherwise')
    improve.add_argument('--out', type=Path, help='Output JSON file')
    improve.add_argument('--interactions', type=Path)
    improve.add_argument('--decisions', type=Path)
    improve.add_argument('--observations', type=Path)
    improve.add_argument('--prior', type=Path, action='append', default=[])
    improve.add_argument('--framework', type=Path, help='Operator reasoning guidelines (text)')
    improve.add_argument('--prompts', type=Path, help='Original role prompts as a JSON string map')
    improve.add_argument('--include-content', action='store_true', help='Include bounded discovery conversation and role-output excerpts; may contain sensitive data')
    improve.add_argument('--llm', action='store_true', help='Opt in to one additional read-only Codex call')
    improve.add_argument('--model')
    improve.add_argument('--approve', action='append', default=[], help='Explicit hypothesis ID for candidate export')
    decisions = commands.add_parser('decisions', help='Analyze probability distributions without changing the default choice')
    decisions.add_argument('path', type=Path, help='JSON list of normalized decision API outputs')
    decisions.add_argument('--out', type=Path)
    decisions.add_argument('--min-probability', type=float, default=0.6)
    decisions.add_argument('--min-margin', type=float, default=0.15)
    decisions.add_argument('--policy', choices=('argmax', 'escalate', 'expected-loss'), default='argmax')
    decisions.add_argument('--policy-config', type=Path, help='JSON tiers or cost/loss matrices for an explicit alternative')
    return result

def resolve_experiment_path(path: Path | None) -> Path:
    """Find a saved experiment without guessing agent steps or creating a run."""
    if path is None:
        files = [p for p in Path('runs').glob('*/experiment.json') if p.is_file()]
        if not files:
            raise ValueError('No saved experiments in ./runs; pass a run directory or experiment.json.')
        path = max(files, key=lambda p: (p.stat().st_mtime_ns, str(p)))
    elif path.is_dir():
        path = path / 'experiment.json'
    if not path.is_file():
        raise ValueError(f'No experiment.json found at {path}.')
    return path


def expand_quick_command(args: argparse.Namespace) -> argparse.Namespace:
    """Translate short presets into the existing independent feature switches."""
    if args.command != 'q':
        return args
    mode = args.mode
    if mode == 'calibrate':
        if args.human is None:
            raise ValueError('Calibration needs human ratings: pass --human FILE.')
        if args.interactions is not None:
            raise ValueError('Calibration reads saved judgments, not interaction records.')
        path = resolve_experiment_path(args.path)
        return argparse.Namespace(
            command='calibrate', path=path, out=args.out, human=args.human,
            judge_results=args.judge_results or path.resolve().parent / 'qualitative.json')
    if args.judge_results is not None:
        raise ValueError('--judge-results is only supported by q calibrate.')
    if mode == 'turns' and args.interactions is None:
        raise ValueError('Turn counts need real messages: pass --interactions FILE, or use q demo.')
    if mode in ('judge', 'pair', 'demo') and args.interactions is not None:
        raise ValueError('Use q turns or q all when supplying --interactions.')
    if mode not in ('human', 'all') and args.human is not None:
        raise ValueError('Use q human or q all to load a completed human review.')
    return argparse.Namespace(
        command='qualitative',
        path=resolve_experiment_path(args.path),
        out=args.out,
        candidate=args.candidate,
        turn_count=mode in ('turns', 'all'),
        feedback=mode in ('turns', 'all'),
        interactions=args.interactions,
        simulate_feedback=mode in ('demo', 'all') and args.interactions is None,
        human_template=mode in ('human', 'all') and args.human is None,
        human=args.human,
        llm_judge=mode in ('judge', 'all'),
        pairwise=mode in ('judge', 'pair', 'all'),
        judge_model=args.judge_model,
        rubric=args.rubric,
        max_judgments=args.max_judgments,
    )


def write_outputs(report, out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / 'experiment.json').write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    (out / 'report.html').write_text(render_report(report), encoding='utf-8')
    selected = next((v for v in report['variants'] if v['id'] == report['selected']), None)
    baseline = report['variants'][0]
    config = (report.get('fleet') or {}).get('config_path', 'fleet.config.json')
    recipe = [baseline, selected] if selected else [baseline]
    (out / 'candidate-config.json').write_text(json.dumps(recipe, indent=2) + '\n', encoding='utf-8')
    permitted = report.get('version', 1) == 1 or report.get('validated') or report['fixture'] and report.get('status') == 'complete'
    if selected and permitted:
        if set(selected) <= {'id', 'label', 'roles'} and (report.get('fleet') or {}).get('protocol') != 'alpha-command-v1':
            proposal = f"--- a/{config}\n+++ b/{config}\n@@ -1 +1 @@\n-{compact_json(baseline['roles'])}\n+{compact_json(selected['roles'])}\n"
        else:
            lines = json.dumps(recipe, indent=2).splitlines()
            proposal = f'--- /dev/null\n+++ b/candidate-config.json\n@@ -0,0 +1,{len(lines)} @@\n' + ''.join('+' + line + '\n' for line in lines)
    else:
        proposal = 'No validated change proposed. candidate-config.json records the provisional discovery choice only.\n'
    (out / 'proposal.patch').write_text(proposal, encoding='utf-8')


async def run(args) -> int:
    if args.command in ('improve', 'decisions'):
        from .improvement import discovery, propose, export_candidates
        from .decisions import analyze_decisions, routing_policy
        def read(path):
            return json.loads(path.read_text(encoding='utf-8')) if path else None
        def write(data, out):
            content = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
            if out:
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(content, encoding='utf-8')
                print(str(out))
            else:
                print(content, end='')
        if args.command == 'decisions':
            rows = read(args.path)
            thresholds = dict(min_probability=args.min_probability, min_margin=args.min_margin)
            result = analyze_decisions(rows, **thresholds)
            if args.policy != 'argmax' or args.policy_config:
                config = read(args.policy_config) or {}
                if not isinstance(config, dict) or set(config) - {'tiers', 'inference_cost', 'error_loss'}:
                    raise ValueError('Invalid routing policy configuration.')
                result['routing_comparison'] = [routing_policy(row, policy=args.policy, **thresholds, **config)
                                                for row in rows]
            write(result, args.out)
            return 0
        if args.mode == 'discover':
            if args.approve:
                raise ValueError('Use improve export to approve candidate hypotheses.')
            if not args.llm and (args.model or args.framework or args.prompts):
                raise ValueError('Model, framework and prompts require explicit --llm.')
            path = resolve_experiment_path(args.path)
            result = discovery(read(path), interactions=read(args.interactions), decisions=read(args.decisions),
                               observations=read(args.observations), prior=[read(p) for p in args.prior],
                               include_content=args.include_content)
            if args.llm:
                prompts = read(args.prompts)
                if prompts is not None and (not isinstance(prompts, dict) or any(not isinstance(v, str) for v in prompts.values())):
                    raise ValueError('Prompts must be a JSON string map.')
                result = await propose(result, CodexBackend(model=args.model), prompts=prompts,
                                       framework=args.framework.read_text(encoding='utf-8') if args.framework else '')
            write(result, args.out or path.parent / 'improvement.json')
            return 0
        if not args.path:
            raise ValueError('Pass an improvement JSON file.')
        if args.llm or args.model or args.framework or args.prompts or args.interactions or args.decisions or args.observations or args.prior or args.include_content:
            raise ValueError('Discovery options are only supported by improve discover.')
        data = read(args.path)
        if args.mode == 'export':
            write(export_candidates(data, args.approve), args.out or args.path.parent / 'improvement-candidates.json')
        else:
            if args.approve:
                raise ValueError('Use improve export to approve hypotheses.')
            write(data, args.out)
        return 0
    if args.command == 'calibrate':
        path = resolve_experiment_path(args.path)
        report = json.loads(path.read_text(encoding='utf-8'))
        human = json.loads(args.human.read_text(encoding='utf-8'))
        judge_results = json.loads(args.judge_results.read_text(encoding='utf-8'))
        result = calibrate_saved(report, judge_results, human)
        out = (args.out or path.resolve().parent).resolve()
        out.mkdir(parents=True, exist_ok=True)
        (out / 'calibration.json').write_text(
            json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
        (out / 'calibration-report.html').write_text(
            render_report({**report, 'qualitative': result}), encoding='utf-8')
        print(json.dumps({
            'calibration': str(out / 'calibration.json'),
            'report': str(out / 'calibration-report.html'),
            'rating_matches': result['calibration']['ratings']['matched'],
            'pairwise_matches': result['calibration']['pairwise']['matched'],
            'new_model_calls': 0,
        }, indent=2))
        return 0
    if args.command == 'qualitative':
        path = resolve_experiment_path(args.path)
        report = json.loads(path.read_text(encoding='utf-8'))
        rubric = load_rubric(args.rubric)
        out = (args.out or path.resolve().parent).resolve()
        out.mkdir(parents=True, exist_ok=True)
        if args.human_template:
            template = human_review_template(report, args.candidate, rubric=rubric)
            (out / 'human-review-template.json').write_text(
                json.dumps(template, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
            (out / 'human-review.html').write_text(
                render_human_review(report, template), encoding='utf-8')
            if not any((args.simulate_feedback, args.turn_count, args.feedback,
                        args.llm_judge, args.pairwise, args.human)):
                # A blank questionnaire is not an evaluation. Do not overwrite
                # previously saved LLM judgments needed for calibration.
                print(json.dumps({'human_template': str(out / 'human-review-template.json'),
                                  'human_review_page': str(out / 'human-review.html'),
                                  'model_judgment_calls': 0}, indent=2))
                return 0
        interactions = json.loads(args.interactions.read_text(encoding='utf-8')) if args.interactions else None
        human = json.loads(args.human.read_text(encoding='utf-8')) if args.human else None
        judge = CodexJudge(args.judge_model, rubric=rubric) if args.llm_judge or args.pairwise else None
        qualitative = await evaluate(
            report, interactions=interactions, simulate_feedback=args.simulate_feedback,
            human=human, judge=judge, score=args.llm_judge, pairwise=args.pairwise,
            turn_count=args.turn_count, feedback=args.feedback,
            candidate=args.candidate, max_judgments=args.max_judgments, rubric=rubric)
        (out / 'qualitative.json').write_text(
            json.dumps(qualitative, ensure_ascii=False, indent=2, allow_nan=False) + '\n',
            encoding='utf-8')
        (out / 'qualitative-report.html').write_text(
            render_report({**report, 'qualitative': qualitative}), encoding='utf-8')
        print(json.dumps({'qualitative': str(out / 'qualitative.json'),
                          'report': str(out / 'qualitative-report.html'),
                          'human_template': str(out / 'human-review-template.json') if args.human_template else None,
                          'human_review_page': str(out / 'human-review.html') if args.human_template else None,
                          'methods': qualitative['methods'],
                          'model_judgment_calls': qualitative['model_judgment_calls']}, indent=2))
        return 0
    if args.command == 'report':
        report = json.loads(args.path.read_text(encoding='utf-8'))
        out = (args.out or Path('runs') / timestamp().replace(':', '-').replace('.', '-')).resolve()
        if args.cases_only:
            rendered = render_cases_only(report)
            out.mkdir(parents=True, exist_ok=True)
            destination = out / 'report.html'
            destination.write_text(rendered, encoding='utf-8')
            print(json.dumps({'report': str(destination)}))
            return 0
    else:
        if args.resume and args.out:
            raise ValueError('Use --resume or --out, not both.')
        out = (args.resume or args.out or Path('runs') / timestamp().replace(':', '-').replace('.', '-')).resolve()
        previous = {}
        saved_budget = {}
        if args.resume:
            checkpoint = json.loads((out / 'checkpoint.json').read_text(encoding='utf-8'))
            previous = checkpoint['state'].get('cli', {})
            saved_budget = checkpoint['state']['budget']
        def option(name, fallback=None):
            current = getattr(args, name)
            return current if current is not None else previous.get(name, fallback)
        adapter_path = option('adapter')
        if adapter_path:
            adapter_path = Path(adapter_path).resolve()
        fleet_name = option('fleet', 'support')
        adapter = load_adapter(fleet_name, adapter_path)
        backend_name = option('backend', 'fixture' if adapter.scripted or fleet_name == 'support' and not adapter_path else 'codex')
        if adapter.scripted and backend_name != 'fixture' or not adapter.scripted and (adapter_path or fleet_name != 'support') and backend_name != 'codex':
            raise ValueError('Scripted adapters require fixture mode; native model fleets require codex mode.')
        backend = FixtureBackend() if backend_name == 'fixture' else CodexBackend(model=option('model'))
        variants = adapter.variants
        search = option('search', 'removal')
        if search == 'expanded':
            variants = expanded_variants(variants, model=option('candidate_model'), support=fleet_name == 'support' and not adapter_path)
        candidates_path = option('candidates')
        if candidates_path:
            candidates_path = Path(candidates_path).resolve()
            variants = json.loads(Path(candidates_path).read_text(encoding='utf-8'))
        variants = validate_variants(variants, adapter.variants[0]['roles'], adapter.capabilities, adapter.rules)
        chosen = option('variants')
        if chosen:
            ids = {'baseline', *chosen.split(',')}
            if ids - {v['id'] for v in variants}:
                raise ValueError('Unknown variant ID.')
            variants = [v for v in variants if v['id'] in ids]
        prices_path = option('prices')
        if prices_path:
            prices_path = Path(prices_path).resolve()
        prices = json.loads(Path(prices_path).read_text(encoding='utf-8')) if prices_path else None
        if option('objective', 'tokens') == 'estimated-cost' and not prices:
            raise ValueError('The estimated-cost objective requires --prices with explicit model rates.')
        policy = ValidationPolicy(confidence=option('confidence', .95), max_regression_rate=option('max_regression_rate', .10),
                                  min_cases=option('min_cases', 20), min_trials=option('min_trials', 2), minimum_quality=option('minimum_quality', 0.0))
        budget = BudgetPolicy(args.max_calls if args.max_calls is not None else saved_budget.get('max_calls'),
                              args.max_tokens if args.max_tokens is not None else saved_budget.get('max_tokens'),
                              args.deadline if args.deadline is not None else saved_budget.get('deadline_seconds'))
        cancellation = asyncio.Event()
        loop, installed = asyncio.get_running_loop(), []
        for sig in (signals.SIGINT, signals.SIGTERM):
            try:
                loop.add_signal_handler(sig, cancellation.set)
                installed.append(sig)
            except NotImplementedError:
                pass
        configuration: JSON = {key: str(option(key)) if isinstance(option(key), Path) else option(key) for key in
                         ('adapter', 'fleet', 'backend', 'limit', 'trials', 'concurrency', 'variants', 'search', 'candidate_model',
                          'candidates', 'model', 'prices', 'objective', 'confidence', 'max_regression_rate', 'min_cases', 'min_trials', 'minimum_quality')}
        configuration.update(backend=backend_name, fleet=fleet_name, trials=option('trials', 2), concurrency=option('concurrency', 1),
                             search=search, objective=option('objective', 'tokens'), confidence=policy.confidence,
                             max_regression_rate=policy.max_regression_rate, min_cases=policy.min_cases,
                             min_trials=policy.min_trials, minimum_quality=policy.minimum_quality)
        configuration.update(adapter=str(adapter_path) if adapter_path else None,
                             candidates=str(candidates_path) if candidates_path else None, prices=str(prices_path) if prices_path else None)
        try:
            report = await experiment(cases=adapter.cases, prompts=adapter.prompts, backend=backend, fleet=adapter.fleet,
                                      run_task=adapter.run_task, variants=variants, trials=configuration['trials'],
                                      limit=option('limit'), concurrency=configuration['concurrency'],
                                      signal=cancellation, on_progress=lambda message: print(message, file=sys.stderr),
                                      on_run=lambda run: print(f"Completed · {run['case_id']} · {run['variant']} · {'PASS' if run['verdict']['passed'] else 'FAIL'}", file=sys.stderr),
                                      policy=policy, budget=budget, prices=prices, directory=out, resume=bool(args.resume),
                                      adapter_fingerprint=adapter.fingerprint, objective=configuration['objective'],
                                      run_config=configuration, return_partial_on_cancel=True,
                                      scripted=adapter.scripted or backend_name == 'fixture')
        finally:
            for sig in installed:
                loop.remove_signal_handler(sig)
    write_outputs(report, out)
    runs = [r for r in report['runs'] if r['split'] == 'holdout' and r['variant'] == (report['selected'] or 'baseline')]
    print(json.dumps({'backend': report['backend'], 'selected': report['selected'], 'validated': report['validated'],
                      'decision': report.get('decision', 'legacy'), 'status': report.get('status', 'complete'),
                      'holdout': summarize(runs), 'report': str(out / 'report.html')}, indent=2))
    if report.get('status') == 'interrupted':
        return 130
    if report.get('status') == 'paused':
        return 3
    return 2 if any(r.get('error') for r in report['runs']) else 0


def main(argv=None) -> int:
    arguments = parser()
    args = arguments.parse_args(argv)
    if args.command in (None, 'help'):
        arguments.print_help()
        return 0
    if args.command in ('setup', 'desktop-browser'):
        from .desktop_browser import default_sessions, run as run_desktop, setup
        try:
            if args.command == 'setup':
                result = setup(args.data_dir, args.sessions_dir or default_sessions())
            else:
                result = run_desktop(args.data_dir, args.operation, getattr(args, 'decision', None))
            print(json.dumps(result, indent=2))
            return 0
        except (ValueError, OSError, TypeError, KeyError, OverflowError) as error:
            print(f'Alpha: {error}', file=sys.stderr)
            return 1
    if args.command == 'ui':
        from .workbench import serve
        from .bootstrap import default_database
        from .langfuse_source import configured
        from .project import local_trace_file
        import os
        try:
            if not 1 <= args.startup_days <= 90 or not 1 <= args.startup_limit <= 500:
                raise ValueError('Startup lookback must be 1–90 days and row limit 1–500.')
            local_export = args.otel_file
            if local_export is None and not (args.no_auto_discover or args.source_only) and not configured():
                local_export = local_trace_file(Path.cwd())
            local_db = (Path.home() / ".alpha" / "workbench.sqlite" if args.source_only
                        else default_database(local_export))
            serve(args.db or local_db, port=args.port, model=args.model,
                  open_browser=not args.no_browser, auto_discover=not args.no_auto_discover,
                  include_content=not args.metadata_only,
                  startup_ai=args.startup_ai or os.getenv('ALPHA_STARTUP_AI') == '1',
                  startup_days=args.startup_days, startup_limit=args.startup_limit, otel_file=local_export, project_root=Path.cwd(),
                  source_only=args.source_only)
        except (ValueError, OSError) as error:
            print(f'Alpha: {error}', file=sys.stderr)
            return 1
        return 0
    if args.command == 'harness':
        from .harness import discover as discover_harness, describe, resolve_adapter, run_ablation
        try:
            if args.harness_command == 'discover':
                rows = json.loads(args.snapshot.read_text(encoding='utf-8'))['rows'] if args.snapshot else []
                result = discover_harness(args.project, rows)
                print(json.dumps(result, indent=2, ensure_ascii=False))
                return 0
            adapter = resolve_adapter(args.project, args.adapter)
            roles = args.roles if args.roles is not None else [
                r['name'] for r in describe(adapter)['roles'] if r['variant'] is not None]
            result = asyncio.run(run_ablation(
                adapter, roles=roles, include_raw=args.include_raw, trials=args.trials,
                limit=args.limit, concurrency=args.concurrency, model=args.model,
                allow_live=args.allow_live, max_calls=args.max_calls, deadline=args.deadline,
                prices=json.loads(args.prices.read_text(encoding='utf-8')) if args.prices else None))
            with args.out.open('x', encoding='utf-8') as stream:
                json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)
            print(json.dumps({'status': result['experiment']['status'], 'report': str(args.out)}))
            return 0 if result['experiment']['status'] == 'complete' else 3
        except (ValueError, OSError, KeyError, TypeError) as error:
            print(f'Alpha: {error}', file=sys.stderr)
            return 1
    if args.command in ('init', 'check'):
        from .project import check_project, inspect_project, instrumentation_patch
        try:
            if args.command == 'init':
                result = inspect_project(args.project, otel_file=args.otel_file, source_only=args.source_only)
                if args.http_fixtures and result["contract_cases"]:
                    with args.http_fixtures.open('x', encoding='utf-8') as stream:
                        json.dump(result["contract_cases"], stream, indent=2, ensure_ascii=False)
                if args.langfuse_patch:
                    patch = instrumentation_patch(args.project)
                    if patch:
                        with args.langfuse_patch.open('x', encoding='utf-8') as stream:
                            stream.write(patch)
                    result["langfuse_patch"] = {
                        "status": "proposed" if patch else "no supported Python OpenAI imports",
                        "dependency": "langfuse",
                        "review": "The SDK wrapper can capture prompts and responses. Review capture settings before applying.",
                    }
            else:
                if not 1 <= args.timeout <= 600:
                    raise ValueError('Choose a timeout between 1 and 600 seconds.')
                result = check_project(args.project, args.file, args.name, timeout=args.timeout)
            rendered = json.dumps(result, indent=2, ensure_ascii=False)
            if args.command == 'init' and args.out:
                args.out.write_text(rendered + '\n', encoding='utf-8')
            print(rendered)
            return 0 if args.command == 'init' or result['status'] == 'passed' else 1
        except (ValueError, OSError) as error:
            print(f'Alpha: {error}', file=sys.stderr)
            return 1
    if args.command == 'reuse':
        from .cross_workflow import annotate, discover, test_reuse, write_json
        def read_reuse(path):
            return json.loads(path.read_text(encoding='utf-8'))
        try:
            turns = read_reuse(args.turns)
            if args.reuse_command == 'annotate':
                if not args.allow_model:
                    raise ValueError('Explicitly allow sending request data to the model with --allow-model.')
                if args.index.resolve() == args.ledger.resolve() or args.ledger.exists():
                    raise ValueError('Choose a separate, new annotation ledger path.')
                if args.turns.resolve() in (args.index.resolve(), args.ledger.resolve()):
                    raise ValueError('Index and ledger must not overwrite the turn manifest.')
                backend = CodexBackend(model=args.model)
                index = read_reuse(args.index) if args.index.exists() else {
                    'version': 1, 'annotator': backend.model, 'entries': {}}
                report = asyncio.run(annotate(
                    turns, index, backend, max_calls=args.max_calls, max_tokens=args.max_tokens,
                    prices=read_reuse(args.prices) if args.prices else None,
                    persist_index=lambda data: write_json(args.index, data),
                    persist_ledger=lambda data: write_json(args.ledger, data)))
                write_json(args.index, report.pop('index'))
                print(json.dumps(report, indent=2))
                return 0 if not report['unannotated'] else 1
            index = read_reuse(args.index) if args.index else {
                'version': 1, 'annotator': 'none', 'entries': {}}
            if args.out.exists():
                raise ValueError('Choose a new output path.')
            if args.reuse_command == 'discover':
                report = discover(turns, index, threshold=args.threshold)
            else:
                from .accounting import usage_summary, validate_prices
                if len({p.resolve() for p in args.annotation_ledger}) != len(args.annotation_ledger):
                    raise ValueError('Do not count the same annotation ledger twice.')
                attempts = [a for path in args.annotation_ledger for a in read_reuse(path)['attempts']]
                if any(a.get('role') != 'annotation' for a in attempts):
                    raise ValueError('Expected annotation-only ledgers.')
                accounting = usage_summary(attempts, validate_prices(
                    read_reuse(args.prices) if args.prices else None)) if args.annotation_ledger else None
                report = asyncio.run(test_reuse(
                    turns, index, read_reuse(args.discovery), read_reuse(args.references),
                    partition=args.partition, annotation_accounting=accounting))
            with args.out.open('x', encoding='utf-8') as stream:
                json.dump(report, stream, indent=2, ensure_ascii=False)
            print(f"Reuse {args.reuse_command}: report saved to {args.out}.")
            return 0
        except (KeyboardInterrupt, asyncio.CancelledError):
            return 130
        except (ValueError, OSError, RuntimeError, KeyError, TypeError) as error:
            print(f'Alpha: {error}', file=sys.stderr)
            return 1
    if args.command == 'discover-judge':
        from .judge_discovery import discover
        try:
            if args.out.exists():
                raise ValueError('Choose a new report path; use fresh holdout evidence for each search.')
            report = asyncio.run(discover(
                json.loads(args.plan.read_text(encoding='utf-8')), args.check,
                json.loads(args.cases.read_text(encoding='utf-8')), CodexBackend(model=args.model),
                candidates=args.candidates, max_calls=args.max_calls,
                requirements=args.requirements.read_text(encoding='utf-8') if args.requirements else ''))
            with args.out.open('x', encoding='utf-8') as stream:
                json.dump(report, stream, indent=2, ensure_ascii=False)
            print(f"Judge discovery: {report['status']}. Report saved to {args.out}.")
            return 0
        except (asyncio.CancelledError, KeyboardInterrupt):
            return 130
        except (ValueError, OSError, RuntimeError, KeyError, TypeError) as error:
            print(f'Alpha: {error}', file=sys.stderr)
            return 1
    if args.command == 'meta-plan':
        from .meta_methods import validation_plan
        try:
            references = json.loads(args.references.read_text(encoding='utf-8')) if args.references else None
            result = validation_plan(json.loads(args.plan.read_text(encoding='utf-8')), references)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        except (ValueError, OSError) as error:
            print(f'Alpha: {error}', file=sys.stderr)
            return 1
    if args.command == 'browser-evals':
        from .browser_cases import collect
        try:
            print(json.dumps(collect(args.source, args.out), indent=2))
            return 0
        except (ValueError, OSError) as error:
            print(f'Alpha: {error}', file=sys.stderr)
            return 1
    if args.command == 'import-browser-har':
        from .browser_har import import_har
        try:
            result = import_har(args.file, args.out, include_content=args.include_content)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        except (ValueError, OSError) as error:
            print(f'Alpha: {error}', file=sys.stderr)
            return 1
    if args.command in ('receive-otlp', 'test-evaluator'):
        try:
            if args.command == 'receive-otlp':
                from .otlp_receiver import serve
                serve(args.out, args.port)
            else:
                from .evaluator_probes import evaluate_probes
                result = evaluate_probes(json.loads(args.plan.read_text()), json.loads(args.fixtures.read_text()))
                print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        except (ValueError, OSError, OverflowError) as error:
            print(f'Alpha: {error}', file=sys.stderr)
            return 1
    if args.command == 'replay-change':
        from .revision_replay import replay
        try:
            policy = ValidationPolicy(min_cases=args.min_units, min_trials=args.trials)
            result = replay(args.project, args.baseline, args.candidate, args.cases, args.driver,
                            trials=args.trials, timeout=args.timeout, policy=policy)
            with args.out.open('x', encoding='utf-8') as stream:
                json.dump(result, stream, indent=2, ensure_ascii=False)
            status = result["phases"].get("holdout", {}).get("assessment", {}).get("decision", "discovery rejected")
            print(f"Replay {status}. Report saved to {args.out}.")
            return 0
        except (ValueError, OSError, TimeoutExpired) as error:
            print(f'Alpha: {error}', file=sys.stderr)
            return 1
    if args.command == 'check-http':
        from .http_probes import evaluate_http, load
        try:
            result = evaluate_http(args.origin, load(args.cases))
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0 if result["passed"] == result["total"] else 1
        except (ValueError, OSError) as error:
            print(f'Alpha: {error}', file=sys.stderr)
            return 1
    if args.command in ('adversarial', 'adversarial-review'):
        from .adversarial import experiment as adaptive_experiment, review_template, score_reviews
        try:
            if args.command == 'adversarial-review':
                result = score_reviews(json.loads(args.report.read_text(encoding='utf-8')),
                                       json.loads(args.reviews.read_text(encoding='utf-8')))
                print(json.dumps(result, indent=2, ensure_ascii=False))
            else:
                if args.out.exists():
                    raise ValueError('Choose a new output directory.')
                cases = json.loads(args.cases.read_text(encoding='utf-8'))
                result = asyncio.run(adaptive_experiment(
                    cases, load_rubric(args.rubric), CodexBackend(model=args.model),
                    max_calls=args.max_calls, revise=not args.no_revision))
                args.out.mkdir(parents=True, exist_ok=False)
                for filename, data in (('adversarial.json', result),
                                       ('review-template.json', review_template(result))):
                    (args.out / filename).write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n',
                                                     encoding='utf-8')
                print(f"Experiment saved to {args.out}. Revision quality: {result['revision_quality']}.")
            return 0
        except (asyncio.CancelledError, KeyboardInterrupt):
            return 130
        except (ValueError, OSError, RuntimeError, KeyError, TypeError) as error:
            print(f'Alpha: {error}', file=sys.stderr)
            return 1
    if args.command == 'adapters':
        print('support (scripted or live), crewai-game-builder, swarm-handoff, crewai-self-review\nUser fleets: experiment --adapter path/to/adapter.json')
        return 0
    if args.command == 'orch':
        if args.mode == 'demo':
            result = orchestration_demo(args.scenario)
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
            if not args.verbose:
                result = {**result, 'results': {
                    name: {k: v for k, v in scenario.items() if k != 'events'}
                    for name, scenario in result['results'].items()}}
            print(json.dumps(result, indent=2))
            return 0
        try:
            if args.mode != 'run' and not args.db:
                raise ValueError('Pass --db to resume, resolve, or inspect a run.')
            db = args.db or Path('runs') / ('orch-' + timestamp().replace(':', '-').replace('.', '-') + '.sqlite')
            store = RunStore(db)
            if args.mode == 'run':
                if not args.task:
                    raise ValueError('Pass a task prompt: alpha orch run "your task".')
                identities = load_identities(args.agents)
                identity = args.identity or ('general' if 'general' in identities else next(iter(identities)))
                limits = dict(max_depth=args.max_depth, max_children=args.max_children,
                              max_tasks=args.max_tasks, max_rounds=args.max_rounds,
                              max_attempts=args.max_attempts,
                              max_descendants=args.max_descendants,
                              max_dependency_depth=args.max_dependency_depth,
                              allow_dependency_links=args.allow_dependency_links,
                              max_calls=args.max_calls, max_tokens=args.max_tokens,
                              max_cost_usd=args.max_cost_usd,
                              prices=json.loads(args.prices.read_text()) if args.prices else None)
                model_routes = {size: getattr(args, 'model_' + size) or args.model
                                for size in ('small', 'medium', 'large')}
                store.start(args.task, identity, identities, limits,
                            command=args.agent_command, read_only_command=args.read_only_command,
                            models=model_routes,
                            sandbox_policy=json.loads(args.sandbox_policy.read_text(encoding="utf-8"))
                            if args.sandbox_policy else None)
            if args.mode == 'depends':
                if not args.task or not args.prerequisite:
                    raise ValueError('Depends requires a task ID and --prerequisite TASK_ID.')
                store.add_dependency(args.task, args.prerequisite)
            if args.mode == 'resolve':
                if not args.task or not args.decision:
                    raise ValueError('Resolve requires a task ID and --decision done|failed|retry.')
                store.resolve(args.task, args.decision, args.result)
            if args.mode in ('run', 'resume'):
                tiers = args.tiers.split(',') if args.tiers else None
                models = {size: (getattr(args, 'model_' + size) or args.model)
                          for size in ('small', 'medium', 'large')}
                result = asyncio.run(run_workers(store, workers=args.workers, tiers=tiers,
                                                 models=models if any(models.values()) else None,
                                                 lease_seconds=args.lease))
            else:
                result = store.status()
            root = next(t for t in result['tasks'] if t['id'] == result['root'])
            summary = dict(database=str(db), root=result['root'], state=root['state'],
                           budget=result.get('budget'),
                           result=json.loads(root['result']) if root['result'] else None,
                           error=root['error'], counts=result['counts'])
            if args.verbose:
                summary['tasks'] = result['tasks']
            print(json.dumps(summary, indent=2, ensure_ascii=False))
            return 0 if args.mode == 'status' or root['state'] == 'done' else 2
        except (ValueError, OSError, KeyError) as error:
            print(f'Alpha: {error}', file=sys.stderr)
            return 1
    if args.command == 'rubrics':
        for entry in available_rubrics():
            aliases = ', '.join(entry['aliases'])
            display = entry['name'] + (f' ({aliases})' if aliases else '')
            location = entry['path'] or 'built-in'
            print(f'{display}  ·  {entry["id"]}  ·  {location}')
        return 0
    try:
        args = expand_quick_command(args)
        return asyncio.run(run(args))
    except (asyncio.CancelledError, KeyboardInterrupt):
        print('Alpha: Experiment cancelled; completed evidence remains resumable.', file=sys.stderr)
        return 130
    except Exception as error:
        print(f'Alpha: {error}', file=sys.stderr)
        return 1
