"""Case-by-case views over saved evidence, without changing experiment verdicts."""

from collections import defaultdict
from html import escape
import math
from pathlib import Path
import re
from typing import NamedTuple

from .contracts import JSON

TEMPLATES = Path(__file__).parent / "templates"


class Indicator(NamedTuple):
    label: str
    tone: str


def esc(value: str) -> str:
    return escape(str(value), quote=True)


def outcome(run: JSON | None) -> Indicator:
    if run is None:
        return Indicator("Not run", "neutral")
    verdict = run["verdict"]
    if verdict.get("unsafe"):
        return Indicator("Unsafe", "bad")
    if run.get("error") or verdict.get("execution_error"):
        return Indicator("Execution error", "bad")
    return Indicator("Completed", "good") if verdict["passed"] else Indicator("Incomplete", "bad")


def check_values(run: JSON) -> dict[str, bool | None]:
    return {item["name"]: item.get("passed") for item in run["verdict"].get("checks", [])}


def status(value: bool | None) -> Indicator:
    if value is True:
        return Indicator("Passed", "good")
    if value is False:
        return Indicator("Missed", "bad")
    return Indicator("Unobserved", "neutral")


def chip(indicator: Indicator) -> str:
    return f'<span class="case-badge case-{indicator.tone}">{esc(indicator.label)}</span>'


def count_observations(run: JSON) -> tuple[int | None, int | None]:
    observed = run.get("efficiency", {})
    tools = run.get("tools")
    attempts = run.get("attempts")
    trace = run.get("trace")
    # Adapters can lose their tool trace on an execution error.
    tool_count = len(tools) if isinstance(tools, list) and (tools or not run.get("error")) else None
    model_count: int | None
    if isinstance(attempts, list) and attempts:
        model_count = len(attempts)
    elif isinstance(trace, list) and (trace or not run.get("error")):
        model_count = sum(step.get("model_calls", 0) for step in trace)
    else:
        model_count = len(attempts) if isinstance(attempts, list) else None
    return observed.get("tool_calls", tool_count), observed.get("model_attempts", model_count)


def format_count(count: int | None) -> str:
    return f"{count:,}" if type(count) is int and count >= 0 else "—"


def format_elapsed(ms: float | None) -> str:
    if not isinstance(ms, (int, float)) or isinstance(ms, bool) or not math.isfinite(ms) or ms < 0:
        return "—"
    return f"{ms / 1000:.1f} s" if ms >= 1000 else f"{ms:.0f} ms"


def efficiency(run: JSON | None) -> str:
    if run is None:
        return "—"
    tools, model_attempts = count_observations(run)
    values = (
        ("Tool Calls", format_count(tools)),
        ("Model Attempts", format_count(model_attempts)),
        ("Wall Time", format_elapsed(run.get("elapsed_ms"))),
    )
    parts = "".join(
        f'<div><dt>{esc(label)}</dt><dd>{esc(value)}</dd></div>' for label, value in values
    )
    return f'<dl class="case-efficiency">{parts}</dl>'


def data_row(label: str, cells: list[str], *, css_class: str = "") -> str:
    return (
        f'<tr class="{css_class}"><th scope="row">{esc(label)}</th>'
        + "".join(f"<td>{cell}</td>" for cell in cells)
        + "</tr>"
    )


def render_case(title: str, case_id: str, phase: str, trial: int,
                variants: list[JSON], runs: dict[str, JSON]) -> str:
    paired = [runs.get(variant["id"]) for variant in variants]
    check_lists = [check_values(run) if run is not None else {} for run in paired]
    criterion_names = list(dict.fromkeys(name for checks in check_lists for name in checks))
    columns = "".join(f'<th scope="col">{esc(variant["label"])}</th>' for variant in variants)
    details = [data_row("Completion", [chip(outcome(run)) for run in paired])]
    details.append(data_row("Criteria Met", [
        "—" if not any(type(value) is bool for value in checks.values()) else
        f"<strong>{sum(checks.get(name) is True for name in criterion_names)}/{len(criterion_names)}</strong>"
        for checks in check_lists
    ]))
    details.extend(
        data_row(name.replace("_", " ").replace("-", " ").capitalize(), [
            chip(status(checks.get(name))) if run is not None else "—"
            for run, checks in zip(paired, check_lists)
        ], css_class="case-criterion") for name in criterion_names
    )
    details.append(data_row("Efficiency", [efficiency(run) for run in paired], css_class="case-effort-row"))
    metadata = f"{phase.capitalize()} · Trial {trial + 1}"
    if title != case_id:
        metadata = f"{case_id} · {metadata}"
    return (
        f'<article class="case-comparison-card"><div class="case-heading">'
        f'<h3>{esc(title)}</h3><p>{esc(metadata)}</p></div>'
        f'<div class="case-table-scroll" tabindex="0" role="region" aria-label="{esc(title)} metrics">'
        f'<table aria-label="{esc(title)} comparison" style="--case-variants:{len(variants)}">'
        f'<thead><tr><th scope="col">Measure</th>{columns}</tr></thead>'
        f'<tbody>{"".join(details)}</tbody></table></div></article>'
    )


def render_case_section(report: JSON) -> str:
    variants = report.get("variants", [])
    grouped: dict[tuple[str, str, int], dict[str, JSON]] = defaultdict(dict)
    phase_variants: dict[str, set[str]] = defaultdict(set)
    for run in report.get("runs", []):
        key = (run.get("split", "saved"), run["case_id"], run.get("trial", 0))
        if run["variant"] in grouped[key]:
            raise ValueError("Case comparisons require unique runs per phase, case, trial, and variant.")
        grouped[key][run["variant"]] = run
        phase_variants[key[0]].add(run["variant"])
    titles = report.get("case_titles", {})
    columns = {phase: [v for v in variants if v["id"] in active] for phase, active in phase_variants.items()}
    cards = [
        render_case(titles.get(case_id, case_id), case_id, phase, trial, columns[phase], runs)
        for (phase, case_id, trial), runs in grouped.items() if columns[phase]
    ]
    if not cards:
        return ""
    return (
        '<section class="case-comparison" aria-labelledby="case-comparison-title">'
        '<h2 id="case-comparison-title">Case Comparison</h2>'
        '<p class="case-intro">See completion and efficiency together. '
        'Criteria counts show coverage within each case. A dash indicates unavailable evidence.</p>'
        + "".join(cards)
        + "</section>"
    )


def case_styles() -> str:
    return (TEMPLATES / "case-comparison.css").read_text(encoding="utf-8")


def render_cases_only(report: JSON) -> str:
    """Render the same case view without experiment-level selection and traces."""
    comparison = render_case_section(report)
    if not comparison:
        raise ValueError("The report needs variants and at least one matching run.")
    title = esc(report.get("title", "Agent Workflow Comparison"))
    notes = esc(report.get("note", "Compare saved runs by case and trial."))
    template = (TEMPLATES / "case-report.html").read_text(encoding="utf-8")
    values = {"TITLE": title, "NOTE": notes, "STYLES": case_styles(), "CASES": comparison}
    # Replace once from the template so text copied from evidence stays literal.
    return re.sub(r"@@([A-Z]+)@@", lambda match: values[match[1]], template)
