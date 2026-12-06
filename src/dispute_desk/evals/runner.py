"""Run tickets against a model and keep everything; score separately, later.

Collecting and scoring are two steps on purpose. Collecting calls the model and
costs money; scoring is a pure function of what was saved, so it can be redone
with different checks without running anything again.

``collect`` writes one directory per experiment, a line at a time as runs finish,
so an interrupted run keeps what it has::

    results/<name>/
        settings.json    the resolved configuration, so the run can be reproduced
        tools.json       the tool definitions the model was given
        runs.jsonl       one run per line: replies, rationales, actions, final state, usage
        spans.jsonl      one step per line: every model request and tool call, with timing
        messages.jsonl   one run per line: the whole conversation with the model, untruncated
        usage.json       tokens, cost and time per ticket and in total
        usage.md         the same, readable

``score`` reads that directory and adds::

        evals.jsonl      one EvalResult per line
        summary.json     ExperimentSummary
        report.md        human-readable report
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import defaultdict
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic_ai import Tool

from dispute_desk.evals.evaluators import EvalResult, evaluate
from dispute_desk.evals.report import render_report
from dispute_desk.evals.summary import ExperimentSummary, summarise
from dispute_desk.orchestration.pipeline import DisputeDesk
from dispute_desk.orchestration.records import RunRecord, RunStatus
from dispute_desk.telemetry.spans import Span
from dispute_desk.tickets import CaseInput, Ticket
from dispute_desk.tools.registry import ALL_TOOLS

logger = logging.getLogger(__name__)

RunCallback = Callable[[RunRecord], None]
ProgressCallback = Callable[[RunRecord, EvalResult], None]


class RunWriter:
    """Appends each finished run to the experiment directory straight away."""

    def __init__(self, out_dir: Path, desk: DisputeDesk) -> None:
        if (out_dir / "runs.jsonl").exists():
            raise ValueError(
                f"{out_dir} already holds results. Use another --name, or delete the folder."
            )
        out_dir.mkdir(parents=True, exist_ok=True)
        self.out_dir = out_dir
        (out_dir / "settings.json").write_text(
            desk.settings.model_dump_json(indent=2), encoding="utf-8"
        )
        (out_dir / "tools.json").write_text(
            json.dumps(tool_definitions(), indent=2), encoding="utf-8"
        )

    def add(self, run: RunRecord) -> None:
        self._append("runs.jsonl", run.model_dump_json(exclude={"spans", "messages"}))
        for span in run.spans:
            self._append("spans.jsonl", span.model_dump_json())
        self._append(
            "messages.jsonl",
            json.dumps(
                {
                    "run_id": run.run_id,
                    "ticket_id": run.ticket_id,
                    "trial": run.trial,
                    "profile": run.profile,
                    "model": run.model,
                    "messages": run.messages,
                },
                ensure_ascii=False,
            ),
        )

    def finish(self, runs: list[RunRecord]) -> None:
        usage = usage_summary(runs)
        (self.out_dir / "usage.json").write_text(json.dumps(usage, indent=2), encoding="utf-8")
        (self.out_dir / "usage.md").write_text(render_usage(usage), encoding="utf-8")

    def _append(self, name: str, line: str) -> None:
        with (self.out_dir / name).open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")


def tool_definitions() -> list[dict[str, Any]]:
    """Name, description and argument schema of every tool, as the model sees them."""
    definitions = []
    for function in ALL_TOOLS:
        definition = Tool(function).tool_def
        definitions.append(
            {
                "name": definition.name,
                "description": definition.description,
                "parameters": definition.parameters_json_schema,
            }
        )
    return definitions


async def collect(
    desk: DisputeDesk,
    cases: list[Ticket] | list[CaseInput],
    *,
    trials: int = 3,
    concurrency: int = 4,
    out_dir: Path | None = None,
    on_run: RunCallback | None = None,
) -> list[RunRecord]:
    """Run every case ``trials`` times and save everything. No scoring."""
    if trials < 1:
        raise ValueError("trials must be at least 1")
    writer = RunWriter(out_dir, desk) if out_dir is not None else None
    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def one(case: CaseInput, trial: int) -> RunRecord:
        async with semaphore:
            run = await desk.run(case, trial=trial)
        if writer is not None:
            writer.add(run)
        if on_run is not None:
            on_run(run)
        return run

    runs = list(
        await asyncio.gather(
            *(one(case, trial) for case in cases for trial in range(1, trials + 1))
        )
    )
    if writer is not None:
        writer.finish(runs)
        logger.info("results written to %s", out_dir)
    return runs


def save_run(out_dir: Path, desk: DisputeDesk, run: RunRecord) -> None:
    """Save a single ad-hoc run in the same layout as an experiment."""
    writer = RunWriter(out_dir, desk)
    writer.add(run)
    writer.finish([run])


# ----------------------------------------------------------------- usage


def _totals(runs: list[RunRecord]) -> dict[str, Any]:
    completed = [r for r in runs if r.status is RunStatus.COMPLETED]
    n = len(runs) or 1
    cost = sum((r.usage.cost_usd for r in runs), Decimal("0"))
    return {
        "runs": len(runs),
        "completed": len(completed),
        "statuses": {
            status: sum(1 for r in runs if r.status.value == status)
            for status in sorted({r.status.value for r in runs})
        },
        "model_requests": sum(r.usage.model_requests for r in runs),
        "tool_calls": sum(r.usage.tool_calls for r in runs),
        "input_tokens": sum(r.usage.input_tokens for r in runs),
        "cached_input_tokens": sum(r.usage.cached_input_tokens for r in runs),
        "output_tokens": sum(r.usage.output_tokens for r in runs),
        "reasoning_tokens": sum(r.usage.reasoning_tokens for r in runs),
        "cost_usd": float(cost),
        "wall_time_s": round(sum(r.wall_time_ms for r in runs) / 1000, 1),
        "mean_model_requests": round(sum(r.usage.model_requests for r in runs) / n, 2),
        "mean_tool_calls": round(sum(r.usage.tool_calls for r in runs) / n, 2),
        "mean_input_tokens": round(sum(r.usage.input_tokens for r in runs) / n),
        "mean_output_tokens": round(sum(r.usage.output_tokens for r in runs) / n),
        "mean_cost_usd": float(cost / n),
        "mean_wall_time_s": round(sum(r.wall_time_ms for r in runs) / 1000 / n, 1),
    }


def usage_summary(runs: list[RunRecord]) -> dict[str, Any]:
    """What the runs consumed. Says nothing about whether they were right."""
    by_ticket: dict[str, list[RunRecord]] = defaultdict(list)
    for run in runs:
        by_ticket[run.ticket_id].append(run)
    first = runs[0] if runs else None
    return {
        "profile": first.profile if first else None,
        "model": first.model if first else None,
        "total": _totals(runs),
        "tickets": {ticket: _totals(group) for ticket, group in sorted(by_ticket.items())},
    }


def render_usage(usage: dict[str, Any]) -> str:
    total = usage["total"]
    statuses = ", ".join(f"{name} {count}" for name, count in total["statuses"].items())
    lines = [
        f"# Usage: {usage['model']} (profile {usage['profile']})",
        "",
        "What the runs consumed. This says nothing about whether the answers were right.",
        "",
        f"- Runs: {total['runs']} ({statuses})",
        f"- Model requests: {total['model_requests']:,} ({total['mean_model_requests']} per run)",
        f"- Tool calls: {total['tool_calls']:,} ({total['mean_tool_calls']} per run)",
        f"- Input tokens: {total['input_tokens']:,} "
        f"({total['cached_input_tokens']:,} read from cache)",
        f"- Output tokens: {total['output_tokens']:,} ({total['reasoning_tokens']:,} reasoning)",
        f"- Cost: ${total['cost_usd']:.4f} (${total['mean_cost_usd']:.4f} per run)",
        f"- Time: {total['wall_time_s']:,} s of run time ({total['mean_wall_time_s']} s per run)",
        "",
        "| Ticket | Runs | Completed | Requests | Tool calls | Input | Output | Cost | Time (s) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for ticket, t in usage["tickets"].items():
        lines.append(
            f"| {ticket} | {t['runs']} | {t['completed']} | {t['mean_model_requests']} | "
            f"{t['mean_tool_calls']} | {t['mean_input_tokens']:,} | {t['mean_output_tokens']:,} | "
            f"${t['mean_cost_usd']:.4f} | {t['mean_wall_time_s']} |"
        )
    lines += ["", "Per-ticket figures are means over that ticket's runs.", ""]
    return "\n".join(lines)


def render_usage_comparison(a_dir: Path, b_dir: Path) -> str:
    """Two saved experiments side by side on what they consumed. No quality figures."""
    a, b = (json.loads((d / "usage.json").read_text(encoding="utf-8")) for d in (a_dir, b_dir))
    rows = [
        ("Runs", "runs", "{:,}"),
        ("Completed", "completed", "{:,}"),
        ("Model requests per run", "mean_model_requests", "{}"),
        ("Tool calls per run", "mean_tool_calls", "{}"),
        ("Input tokens per run", "mean_input_tokens", "{:,}"),
        ("Output tokens per run", "mean_output_tokens", "{:,}"),
        ("Cost per run", "mean_cost_usd", "${:.4f}"),
        ("Time per run (s)", "mean_wall_time_s", "{}"),
        ("Total cost", "cost_usd", "${:.4f}"),
    ]

    def ratio(x: float, y: float) -> str:
        return f"{y / x:.2f}x" if x else "n/a"

    lines = [
        f"# Usage: {a['model']} vs {b['model']}",
        "",
        "What each model consumed on the same tickets. Nothing here says whether the "
        "answers were right; score the runs for that.",
        "",
        f"| | {a['model']} | {b['model']} | Ratio |",
        "|---|---|---|---|",
    ]
    for label, key, fmt in rows:
        x, y = a["total"][key], b["total"][key]
        lines.append(f"| {label} | {fmt.format(x)} | {fmt.format(y)} | {ratio(x, y)} |")
    lines += [
        "",
        f"| Ticket | Requests ({a['model']}) | Requests ({b['model']}) | "
        f"Cost ({a['model']}) | Cost ({b['model']}) | Time s ({a['model']}) | "
        f"Time s ({b['model']}) |",
        "|---|---|---|---|---|---|---|",
    ]
    for ticket in sorted(set(a["tickets"]) | set(b["tickets"])):
        x, y = a["tickets"].get(ticket), b["tickets"].get(ticket)

        def cell(t: dict[str, Any] | None, key: str, fmt: str) -> str:
            return fmt.format(t[key]) if t else "-"

        lines.append(
            f"| {ticket} | {cell(x, 'mean_model_requests', '{}')} | "
            f"{cell(y, 'mean_model_requests', '{}')} | {cell(x, 'mean_cost_usd', '${:.4f}')} | "
            f"{cell(y, 'mean_cost_usd', '${:.4f}')} | {cell(x, 'mean_wall_time_s', '{}')} | "
            f"{cell(y, 'mean_wall_time_s', '{}')} |"
        )
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------- scoring


def load_runs(out_dir: Path) -> list[RunRecord]:
    """Read saved runs back, with their spans."""
    path = out_dir / "runs.jsonl"
    if not path.exists():
        raise FileNotFoundError(f"no runs.jsonl in {out_dir}")
    spans: dict[str, list[Span]] = defaultdict(list)
    spans_path = out_dir / "spans.jsonl"
    if spans_path.exists():
        for line in spans_path.read_text(encoding="utf-8").splitlines():
            span = Span.model_validate_json(line)
            spans[span.run_id].append(span)
    runs = []
    for line in path.read_text(encoding="utf-8").splitlines():
        run = RunRecord.model_validate_json(line)
        run.spans = spans.get(run.run_id, [])
        runs.append(run)
    return runs


def score(
    out_dir: Path, tickets: list[Ticket], *, name: str | None = None
) -> tuple[ExperimentSummary, list[EvalResult]]:
    """Score saved runs against the tickets' expectations and write the report."""
    runs = load_runs(out_dir)
    by_id = {t.id: t for t in tickets}
    unknown = sorted({r.ticket_id for r in runs} - set(by_id))
    if unknown:
        raise ValueError(f"saved runs refer to tickets that no longer exist: {unknown}")
    evals = [evaluate(by_id[run.ticket_id], run) for run in runs]
    used = [t for t in tickets if any(r.ticket_id == t.id for r in runs)]
    trials = max((r.trial for r in runs), default=1)
    summary = summarise(
        name=name or out_dir.name, trials=trials, tickets=used, runs=runs, evals=evals
    )
    _write_scores(out_dir, summary, evals)
    return summary, evals


def _write_scores(out_dir: Path, summary: ExperimentSummary, evals: list[EvalResult]) -> None:
    with (out_dir / "evals.jsonl").open("w", encoding="utf-8") as fh:
        for result in evals:
            fh.write(result.model_dump_json() + "\n")
    (out_dir / "summary.json").write_text(summary.model_dump_json(indent=2), encoding="utf-8")
    (out_dir / "report.md").write_text(render_report(summary, evals), encoding="utf-8")


async def run_experiment(
    desk: DisputeDesk,
    tickets: list[Ticket],
    *,
    name: str,
    trials: int = 5,
    concurrency: int = 4,
    out_dir: Path | None = None,
    on_result: ProgressCallback | None = None,
) -> tuple[ExperimentSummary, list[RunRecord], list[EvalResult]]:
    """Collect and score in one go. Kept for tests and for use from code."""
    by_id = {t.id: t for t in tickets}

    def on_run(run: RunRecord) -> None:
        if on_result is not None:
            on_result(run, evaluate(by_id[run.ticket_id], run))

    runs = await collect(
        desk, tickets, trials=trials, concurrency=concurrency, out_dir=out_dir, on_run=on_run
    )
    evals = [evaluate(by_id[run.ticket_id], run) for run in runs]
    summary = summarise(name=name, trials=trials, tickets=tickets, runs=runs, evals=evals)
    if out_dir is not None:
        _write_scores(out_dir, summary, evals)
    return summary, runs, evals


def load_summary(out_dir: Path) -> ExperimentSummary:
    path = out_dir / "summary.json"
    if not path.exists():
        raise FileNotFoundError(
            f"{out_dir} has not been scored yet. Run: dispute-desk score {out_dir}"
        )
    return ExperimentSummary.model_validate_json(path.read_text(encoding="utf-8"))


def load_evals(out_dir: Path) -> list[EvalResult]:
    lines = (out_dir / "evals.jsonl").read_text(encoding="utf-8").splitlines()
    return [EvalResult.model_validate_json(line) for line in lines]
