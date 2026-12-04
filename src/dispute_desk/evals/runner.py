"""Run an experiment: every ticket, N trials, bounded concurrency, results on disk.

Output layout (one directory per experiment)::

    results/<name>/
        settings.json   the resolved configuration, so the run can be reproduced
        runs.jsonl      one RunRecord per line (without spans)
        spans.jsonl     one Span per line: every model request and tool call
        evals.jsonl     one EvalResult per line
        summary.json    ExperimentSummary
        report.md       human-readable report
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from pathlib import Path

from dispute_desk.evals.evaluators import EvalResult, evaluate
from dispute_desk.evals.report import render_report
from dispute_desk.evals.summary import ExperimentSummary, summarise
from dispute_desk.orchestration.pipeline import DisputeDesk, Mode
from dispute_desk.orchestration.records import RunRecord
from dispute_desk.tickets import Ticket

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[RunRecord, EvalResult], None]


async def run_experiment(
    desk: DisputeDesk,
    tickets: list[Ticket],
    *,
    name: str,
    trials: int = 5,
    mode: Mode = "multi",
    concurrency: int = 4,
    out_dir: Path | None = None,
    on_result: ProgressCallback | None = None,
) -> tuple[ExperimentSummary, list[RunRecord], list[EvalResult]]:
    if trials < 1:
        raise ValueError("trials must be at least 1")
    semaphore = asyncio.Semaphore(max(1, concurrency))

    async def one(ticket: Ticket, trial: int) -> tuple[RunRecord, EvalResult]:
        async with semaphore:
            run = await desk.run(ticket, trial=trial, mode=mode)
        result = evaluate(ticket, run)
        if on_result is not None:
            on_result(run, result)
        return run, result

    pairs = await asyncio.gather(
        *(one(ticket, trial) for ticket in tickets for trial in range(1, trials + 1))
    )
    runs = [run for run, _ in pairs]
    evals = [result for _, result in pairs]
    summary = summarise(
        name=name, mode=mode, trials=trials, tickets=tickets, runs=runs, evals=evals
    )

    if out_dir is not None:
        write_results(out_dir, desk=desk, summary=summary, runs=runs, evals=evals)
    return summary, runs, evals


def write_results(
    out_dir: Path,
    *,
    desk: DisputeDesk,
    summary: ExperimentSummary,
    runs: list[RunRecord],
    evals: list[EvalResult],
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "settings.json").write_text(
        desk.settings.model_dump_json(indent=2), encoding="utf-8"
    )
    with (out_dir / "runs.jsonl").open("w", encoding="utf-8") as fh:
        for run in runs:
            fh.write(run.model_dump_json(exclude={"spans"}) + "\n")
    with (out_dir / "spans.jsonl").open("w", encoding="utf-8") as fh:
        for run in runs:
            for span in run.spans:
                fh.write(span.model_dump_json() + "\n")
    with (out_dir / "evals.jsonl").open("w", encoding="utf-8") as fh:
        for result in evals:
            fh.write(result.model_dump_json() + "\n")
    (out_dir / "summary.json").write_text(summary.model_dump_json(indent=2), encoding="utf-8")
    (out_dir / "report.md").write_text(render_report(summary, evals), encoding="utf-8")
    logger.info("results written to %s", out_dir)


def load_summary(out_dir: Path) -> ExperimentSummary:
    return ExperimentSummary.model_validate_json(
        (out_dir / "summary.json").read_text(encoding="utf-8")
    )


def load_evals(out_dir: Path) -> list[EvalResult]:
    lines = (out_dir / "evals.jsonl").read_text(encoding="utf-8").splitlines()
    return [EvalResult.model_validate(json.loads(line)) for line in lines if line.strip()]
