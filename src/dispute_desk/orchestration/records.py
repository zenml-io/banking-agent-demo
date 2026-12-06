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
    #: The model could not produce a valid result or valid tool arguments within the
    #: retry budget, ran past its request limit, or overflowed its context window.
    MODEL_ERROR = "model_error"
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
    cached_input_tokens: int = 0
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
            cached_input_tokens=sum(s.cached_input_tokens for s in requests),
            cost_usd=sum((s.cost_usd for s in requests), Decimal("0")),
            model_latency_ms=round(sum(s.duration_ms for s in requests), 3),
        )


class RunRecord(BaseModel):
    run_id: str
    ticket_id: str
    trial: int
    profile: str = Field(description="Model profile that ran the agent, e.g. base")
    model: str = Field(description="Model id sent to the endpoint")
    status: RunStatus = RunStatus.COMPLETED
    error_type: str | None = None
    error_message: str | None = None

    replies: list[str] = Field(default_factory=list, description="One reply per completed turn")
    rationales: list[str] = Field(
        default_factory=list, description="The agent's internal rationale, one per completed turn"
    )
    action_log: list[ActionRecord] = Field(default_factory=list)
    retrievals: list[dict[str, Any]] = Field(
        default_factory=list, description="Knowledge-base searches and reads, in order"
    )
    kitaru_sessions: list[str] = Field(
        default_factory=list, description="Names of the Kitaru sessions this run recorded"
    )
    final_case_status: str = "open"
    final_state: dict[str, Any] = Field(default_factory=dict)

    wall_time_ms: float = 0.0
    usage: Usage = Usage()
    spans: list[Span] = Field(default_factory=list)
    messages: list[dict[str, Any]] = Field(
        default_factory=list,
        description="The whole conversation with the model as of the last turn, untruncated: "
        "instructions, every request and response, every tool call and result",
    )
