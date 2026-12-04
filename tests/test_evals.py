"""Aggregation, stability classes and reports."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo

from dispute_desk.domain.enums import Role
from dispute_desk.evals.report import render_comparison
from dispute_desk.evals.runner import load_evals, load_summary, run_experiment
from dispute_desk.evals.summary import Stability
from dispute_desk.settings import Pricing
from tests.conftest import final, linear_planner
from tests.test_pipeline import GOOD, resolver


def flaky_resolver(fail_every: int):
    """Passes, except every ``fail_every``-th invocation skips the actions."""
    state = {"n": 0}

    def script(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        from tests.conftest import tool_returns

        if not tool_returns(messages):
            state["n"] += 1
            if state["n"] % fail_every == 0:
                return final(info, customer_message="We are looking into it.")
        return resolver(messages, info)

    return script


async def test_experiment_reports_stability_and_cost_per_success(
    make_desk, tickets, tmp_path: Path
) -> None:
    desk = make_desk({**GOOD, Role.PLANNER: linear_planner(), Role.RESOLVER: flaky_resolver(3)})
    summary, _, _ = await run_experiment(
        desk, [tickets["T1-001"]], name="flaky", trials=3, concurrency=1, out_dir=tmp_path / "flaky"
    )

    assert summary.runs_total == 3 and summary.runs_scored == 3
    assert summary.pass_rate.passed == 2 and summary.pass_rate.total == 3
    assert summary.stability[Stability.FLAKY.value] == 1 and summary.flip_rate == 1.0
    assert summary.failures_by_cause == {"incomplete_resolution": 1}
    assert summary.failures_by_suspect_role == {"resolver": 1}
    # The failed run's spend stays in the numerator: total cost / 2 successes.
    assert summary.cost_per_successful_ticket_usd == summary.total_cost_usd / 2
    assert summary.cost_per_successful_ticket_usd > summary.total_cost_usd / 3

    for name in (
        "settings.json",
        "runs.jsonl",
        "spans.jsonl",
        "evals.jsonl",
        "summary.json",
        "report.md",
    ):
        assert (tmp_path / "flaky" / name).is_file()
    assert load_summary(tmp_path / "flaky").pass_rate.passed == 2
    assert len(load_evals(tmp_path / "flaky")) == 3
    report = (tmp_path / "flaky" / "report.md").read_text()
    assert "flaky" in report and "incomplete_resolution" in report


async def test_comparison_report(make_desk, tickets, settings, tmp_path: Path) -> None:
    good = {**GOOD, Role.PLANNER: linear_planner()}
    base, _, _ = await run_experiment(make_desk(good), [tickets["T1-001"]], name="base", trials=2)
    compressed_settings = settings.with_assignment(profile="compressed")
    cand, _, _ = await run_experiment(
        make_desk({**GOOD, Role.PLANNER: linear_planner()}, compressed_settings),
        [tickets["T1-001"]],
        name="compressed",
        trials=2,
    )
    assert set(cand.assignment.values()) == {"compressed"}
    assert cand.cost_per_successful_ticket_usd == base.cost_per_successful_ticket_usd / 2

    report = render_comparison(base, cand)
    assert "base (baseline) vs compressed (candidate)" in report
    assert "-50%" in report  # cost per successful ticket


def test_cached_tokens_are_priced_separately() -> None:
    pricing = Pricing(input_per_mtok="1.00", cached_input_per_mtok="0.10", output_per_mtok="4.00")
    cost = pricing.cost(input_tokens=1_000_000, cached_input_tokens=400_000, output_tokens=0)
    assert cost == Decimal("0.64")
