"""Aggregation, stability classes and reports."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo

from dispute_desk.evals.report import render_comparison
from dispute_desk.evals.runner import load_evals, load_summary, run_experiment
from dispute_desk.evals.summary import Stability
from dispute_desk.settings import Pricing
from tests.conftest import final, step_in_turn
from tests.test_pipeline import GOOD


def flaky(fail_trials: set[int]):
    """Correct, except on the given trial numbers, where it replies without acting."""

    def script(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if step_in_turn(messages) == 0:  # first request of a new run
            state["runs"] += 1
            state["skip"] = state["runs"] in fail_trials
        if state["skip"]:
            return final(info, "We are looking into it.")
        return GOOD(messages, info)

    state = {"runs": 0, "skip": False}
    return script


async def test_experiment_reports_stability_and_cost_per_success(
    make_desk, tickets, tmp_path: Path
) -> None:
    summary, _, _ = await run_experiment(
        make_desk(flaky({3})),
        [tickets["T1-001"]],
        name="flaky",
        trials=3,
        concurrency=1,
        out_dir=tmp_path / "flaky",
    )

    assert (summary.profile, summary.model) == ("base", "base-model")
    assert summary.runs_total == 3 and summary.runs_scored == 3
    assert summary.pass_rate.passed == 2 and summary.pass_rate.total == 3
    assert summary.stability[Stability.FLAKY.value] == 1 and summary.flip_rate == 1.0
    assert summary.failures_by_cause == {"incomplete_resolution": 1}
    # The failed run's spend stays in the numerator: total cost / 2 successes.
    assert summary.cost_per_successful_ticket_usd == summary.total_cost_usd / 2
    assert summary.cost_per_successful_ticket_usd > summary.total_cost_usd / 3

    out = tmp_path / "flaky"
    for name in ("settings.json", "runs.jsonl", "spans.jsonl", "evals.jsonl", "summary.json"):
        assert (out / name).is_file()
    assert load_summary(out).pass_rate.passed == 2
    assert len(load_evals(out)) == 3
    report = (out / "report.md").read_text()
    assert "`base-model` (profile `base`)" in report
    assert "flaky" in report and "incomplete_resolution" in report


async def test_comparison_report(make_desk, tickets, settings) -> None:
    base, _, _ = await run_experiment(make_desk(GOOD), [tickets["T1-001"]], name="base", trials=2)
    cand, _, _ = await run_experiment(
        make_desk(GOOD, settings.with_profile("compressed")),
        [tickets["T1-001"]],
        name="compressed",
        trials=2,
    )
    assert cand.profile == "compressed"
    assert cand.cost_per_successful_ticket_usd == base.cost_per_successful_ticket_usd / 2

    report = render_comparison(base, cand)
    assert "base (baseline) vs compressed (candidate)" in report
    assert "`compressed-model` (profile `compressed`)" in report
    assert "-50%" in report  # cost per successful ticket


async def test_concurrent_runs_do_not_share_state(make_desk, tickets) -> None:
    summary, runs, _ = await run_experiment(
        make_desk(GOOD), [tickets["T1-001"]], name="parallel", trials=6, concurrency=6
    )
    assert summary.pass_rate.passed == 6
    assert {len(r.action_log) for r in runs} == {3}
    assert len({r.run_id for r in runs}) == 6


def test_cached_tokens_are_priced_separately() -> None:
    pricing = Pricing(input_per_mtok="1.00", cached_input_per_mtok="0.10", output_per_mtok="4.00")
    cost = pricing.cost(input_tokens=1_000_000, cached_input_tokens=400_000, output_tokens=0)
    assert cost == Decimal("0.64")
