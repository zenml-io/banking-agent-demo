"""The record of one run: everything the evaluators and reports need, nothing else."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from dispute_desk.domain.models import ActionRecord
from dispute_desk.telemetry.spans import Span, SpanKind


class RunStatus(StrEnum):
    COMPLETED = "completed"
    #: The model endpoint failed. Excluded from quality statistics.
    ENDPOINT_ERROR = "endpoint_error"
    #: The model could not produce valid output or tool arguments within the retry
    #: budget, looped past its request limit, or overflowed its context window.
    MODEL_ERROR = "model_error"
    #: The planner used all its steps without handing over to the resolver.
    BUDGET_EXHAUSTED = "budget_exhausted"
    #: Kitaru recording was on and the server could not record the run.
    RECORDING_ERROR = "recording_error"
    #: A bug in this code base. Excluded from quality statistics; fix and re-run.
    HARNESS_ERROR = "harness_error"


class Usage(BaseModel):
    model_requests: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: Decimal = Decimal("0")
    model_latency_ms: float = 0.0

    @classmethod
    def from_spans(cls, spans: list[Span]) -> Usage:
        requests = [s for s in spans if s.kind is SpanKind.MODEL_REQUEST]
        return cls(
            model_requests=len(requests),
            tool_calls=sum(1 for s in spans if s.kind is SpanKind.TOOL_CALL),
            input_tokens=sum(s.input_tokens for s in requests),
            output_tokens=sum(s.output_tokens for s in requests),
            reasoning_tokens=sum(s.reasoning_tokens for s in requests),
            cost_usd=sum((s.cost_usd for s in requests), Decimal("0")),
            model_latency_ms=round(sum(s.duration_ms for s in requests), 3),
        )


class RunRecord(BaseModel):
    run_id: str
    ticket_id: str
    trial: int
    mode: str
    assignment: dict[str, str] = Field(description="role -> profile used in this run")
    status: RunStatus = RunStatus.COMPLETED
    error_role: str | None = None
    error_type: str | None = None
    error_message: str | None = None

    replies: list[str] = Field(default_factory=list, description="One reply per completed turn")
    role_sequence: list[list[str]] = Field(
        default_factory=list, description="Specialists run in each turn, in order"
    )
    action_log: list[ActionRecord] = Field(default_factory=list)
    kitaru_sessions: list[str] = Field(
        default_factory=list, description="Names of the Kitaru sessions this run recorded"
    )
    retrievals: list[dict[str, Any]] = Field(
        default_factory=list, description="Knowledge-base searches and reads, in order"
    )
    final_case_status: str = "open"
    final_state: dict[str, Any] = Field(default_factory=dict)
    case_file: dict[str, Any] = Field(default_factory=dict)

    wall_time_ms: float = 0.0
    usage: Usage = Usage()
    usage_by_role: dict[str, Usage] = Field(default_factory=dict)
    spans: list[Span] = Field(default_factory=list)
