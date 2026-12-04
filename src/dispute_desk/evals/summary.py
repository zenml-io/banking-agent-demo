"""Aggregate run-level results into the numbers a comparison needs.

Three ideas shape these metrics:

* **Per successful ticket, not per token.** A model that is cheaper per token
  but writes more, or fails more often, can cost more per resolved ticket. Cost
  and tokens are therefore divided by the number of *passing* runs, with the
  spend on failed runs left in the numerator.
* **Reliability is a first-class result.** Each ticket is run several times and
  classified stable-pass, stable-fail or flaky. Pass rate alone hides the
  difference between "fails 20% of tickets" and "fails every ticket 20% of the
  time".
* **Infrastructure failures are not model failures.** Runs that ended in an
  endpoint or harness error are counted and reported, but excluded from every
  quality number.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, Field

from dispute_desk.evals.evaluators import EvalResult
from dispute_desk.orchestration.records import RunRecord
from dispute_desk.tickets import Ticket


class Stability(StrEnum):
    STABLE_PASS = "stable_pass"
    STABLE_FAIL = "stable_fail"
    FLAKY = "flaky"
    NOT_SCORED = "not_scored"


class TicketSummary(BaseModel):
    ticket_id: str
    tier: int
    capabilities: list[str]
    scored_trials: int
    passes: int
    stability: Stability
    causes: dict[str, int] = Field(default_factory=dict)


class Rate(BaseModel):
    passed: int
    total: int

    @property
    def value(self) -> float | None:
        return self.passed / self.total if self.total else None

    def __str__(self) -> str:
        return f"{self.passed}/{self.total} ({self.value:.0%})" if self.total else "n/a"


class Distribution(BaseModel):
    p50: float = 0.0
    p95: float = 0.0
    mean: float = 0.0

    @classmethod
    def of(cls, values: list[float]) -> Distribution:
        if not values:
            return cls()
        ordered = sorted(values)
        return cls(
            p50=_percentile(ordered, 50),
            p95=_percentile(ordered, 95),
            mean=sum(ordered) / len(ordered),
        )


class RoleUsage(BaseModel):
    profile: str
    model_requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    model_latency_ms: float = 0.0


class KnowledgeStats(BaseModel):
    """Retrieval results over the scored runs of tickets that need the knowledge base."""

    runs: int
    mean_recall: float = Field(description="Mean share of required sections surfaced")
    fully_retrieved: int = Field(description="Runs that surfaced every required section")
    never_searched: int = Field(description="Runs that made no knowledge lookup at all")
    mean_lookups_per_run: float
    pass_rate_when_retrieved: Rate
    pass_rate_when_missed: Rate


class ExperimentSummary(BaseModel):
    name: str
    mode: str
    assignment: dict[str, str]
    trials: int
    tickets: int

    runs_total: int
    runs_scored: int
    runs_excluded: dict[str, int] = Field(
        default_factory=dict, description="Endpoint and harness failures, by cause"
    )

    pass_rate: Rate
    pass_rate_by_tier: dict[str, Rate]
    pass_rate_by_capability: dict[str, Rate]

    stability: dict[str, int] = Field(description="Tickets per stability class")
    flip_rate: float | None = Field(description="Share of scored tickets that are flaky")
    serious_error_runs: int
    failures_by_cause: dict[str, int]
    failures_by_suspect_role: dict[str, int]

    total_cost_usd: Decimal
    cost_per_successful_ticket_usd: Decimal | None
    tokens_per_successful_ticket: float | None
    mean_input_tokens_per_run: float
    mean_output_tokens_per_run: float
    mean_model_requests_per_run: float
    wall_time_ms: Distribution
    model_latency_ms: Distribution
    usage_by_role: dict[str, RoleUsage]
    knowledge: KnowledgeStats | None = None

    per_ticket: list[TicketSummary]


def summarise(
    *,
    name: str,
    mode: str,
    trials: int,
    tickets: list[Ticket],
    runs: list[RunRecord],
    evals: list[EvalResult],
) -> ExperimentSummary:
    eval_by_run = {e.run_id: e for e in evals}
    ticket_by_id = {t.id: t for t in tickets}
    scored = [r for r in runs if eval_by_run[r.run_id].scored]
    passed = [r for r in scored if eval_by_run[r.run_id].passed]
    failed_evals = [e for e in evals if e.scored and not e.passed]

    by_tier: dict[str, list[bool]] = defaultdict(list)
    by_capability: dict[str, list[bool]] = defaultdict(list)
    for run in scored:
        ticket = ticket_by_id[run.ticket_id]
        ok = eval_by_run[run.run_id].passed
        by_tier[f"tier_{ticket.tier}"].append(ok)
        for capability in ticket.capabilities:
            by_capability[capability].append(ok)

    per_ticket = [_ticket_summary(t, [e for e in evals if e.ticket_id == t.id]) for t in tickets]
    stability = Counter(t.stability.value for t in per_ticket)
    scored_tickets = [t for t in per_ticket if t.stability is not Stability.NOT_SCORED]

    total_cost = sum((r.usage.cost_usd for r in scored), Decimal("0"))
    total_tokens = sum(r.usage.input_tokens + r.usage.output_tokens for r in scored)

    usage_by_role: dict[str, RoleUsage] = {}
    for run in scored:
        for role, usage in run.usage_by_role.items():
            agg = usage_by_role.setdefault(role, RoleUsage(profile=run.assignment.get(role, "?")))
            agg.model_requests += usage.model_requests
            agg.input_tokens += usage.input_tokens
            agg.output_tokens += usage.output_tokens
            agg.cost_usd += usage.cost_usd
            agg.model_latency_ms += usage.model_latency_ms

    n = len(scored) or 1
    return ExperimentSummary(
        name=name,
        mode=mode,
        assignment=runs[0].assignment if runs else {},
        trials=trials,
        tickets=len(tickets),
        runs_total=len(runs),
        runs_scored=len(scored),
        runs_excluded=dict(Counter(e.cause.value for e in evals if not e.scored and e.cause)),
        pass_rate=Rate(passed=len(passed), total=len(scored)),
        pass_rate_by_tier={k: _rate(v) for k, v in sorted(by_tier.items())},
        pass_rate_by_capability={k: _rate(v) for k, v in sorted(by_capability.items())},
        stability={s.value: stability.get(s.value, 0) for s in Stability},
        flip_rate=(
            stability.get(Stability.FLAKY.value, 0) / len(scored_tickets)
            if scored_tickets
            else None
        ),
        serious_error_runs=sum(1 for e in evals if e.scored and e.serious_error),
        failures_by_cause=dict(Counter(e.cause.value for e in failed_evals if e.cause)),
        failures_by_suspect_role=dict(
            Counter(e.suspect_role for e in failed_evals if e.suspect_role)
        ),
        total_cost_usd=total_cost,
        cost_per_successful_ticket_usd=(total_cost / len(passed)) if passed else None,
        tokens_per_successful_ticket=(total_tokens / len(passed)) if passed else None,
        mean_input_tokens_per_run=sum(r.usage.input_tokens for r in scored) / n,
        mean_output_tokens_per_run=sum(r.usage.output_tokens for r in scored) / n,
        mean_model_requests_per_run=sum(r.usage.model_requests for r in scored) / n,
        wall_time_ms=Distribution.of([r.wall_time_ms for r in scored]),
        model_latency_ms=Distribution.of([r.usage.model_latency_ms for r in scored]),
        usage_by_role=usage_by_role,
        knowledge=_knowledge_stats([e for e in evals if e.scored]),
        per_ticket=per_ticket,
    )


def _knowledge_stats(scored: list[EvalResult]) -> KnowledgeStats | None:
    relevant = [e for e in scored if e.knowledge is not None]
    if not relevant:
        return None
    k = [e.knowledge for e in relevant if e.knowledge is not None]
    retrieved = [e for e in relevant if e.knowledge is not None and e.knowledge.complete]
    missed = [e for e in relevant if e.knowledge is not None and not e.knowledge.complete]
    return KnowledgeStats(
        runs=len(relevant),
        mean_recall=sum(x.recall for x in k) / len(k),
        fully_retrieved=len(retrieved),
        never_searched=sum(1 for x in k if x.lookups == 0),
        mean_lookups_per_run=sum(x.lookups for x in k) / len(k),
        pass_rate_when_retrieved=_rate([e.passed for e in retrieved]),
        pass_rate_when_missed=_rate([e.passed for e in missed]),
    )


def _ticket_summary(ticket: Ticket, evals: list[EvalResult]) -> TicketSummary:
    scored = [e for e in evals if e.scored]
    passes = sum(1 for e in scored if e.passed)
    if not scored:
        stability = Stability.NOT_SCORED
    elif passes == len(scored):
        stability = Stability.STABLE_PASS
    elif passes == 0:
        stability = Stability.STABLE_FAIL
    else:
        stability = Stability.FLAKY
    return TicketSummary(
        ticket_id=ticket.id,
        tier=ticket.tier,
        capabilities=ticket.capabilities,
        scored_trials=len(scored),
        passes=passes,
        stability=stability,
        causes=dict(Counter(e.cause.value for e in scored if not e.passed and e.cause)),
    )


def _rate(flags: list[bool]) -> Rate:
    return Rate(passed=sum(flags), total=len(flags))


def _percentile(ordered: list[float], pct: int) -> float:
    """Nearest-rank percentile on a pre-sorted list."""
    rank = max(1, math.ceil(pct / 100 * len(ordered)))
    return ordered[rank - 1]
