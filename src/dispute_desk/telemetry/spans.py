"""Span recording: one record per model request, tool call and role run.

This is the project's own, dependency-free trace. It exists so that token, cost
and latency numbers are available for every step of every run even when no
tracing backend is configured, and so the evaluation can attribute them to a
role and a model.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class SpanKind(StrEnum):
    MODEL_REQUEST = "model_request"
    TOOL_CALL = "tool_call"
    ROLE_RUN = "role_run"


class SpanStatus(StrEnum):
    OK = "ok"
    ERROR = "error"


class Span(BaseModel):
    span_id: str = Field(default_factory=lambda: uuid.uuid4().hex[:16])
    run_id: str
    ticket_id: str
    trial: int
    turn: int
    role: str
    kind: SpanKind
    name: str
    started_at: datetime
    duration_ms: float = 0.0
    status: SpanStatus = SpanStatus.OK
    error_type: str | None = None
    error_message: str | None = None

    # Model-request fields
    profile: str | None = None
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cached_input_tokens: int = 0
    cost_usd: Decimal = Decimal("0")

    attributes: dict[str, Any] = Field(default_factory=dict)


class SpanRecorder:
    """Collects spans for one run. Not shared between runs."""

    def __init__(
        self,
        *,
        run_id: str,
        ticket_id: str,
        trial: int,
        on_span: Callable[[Span], None] | None = None,
    ) -> None:
        self._on_span = on_span
        self.run_id = run_id
        self.ticket_id = ticket_id
        self.trial = trial
        self.turn = 1
        self.spans: list[Span] = []

    @contextmanager
    def span(self, *, role: str, kind: SpanKind, name: str, **fields: Any) -> Iterator[Span]:
        """Time a block of work. Exceptions are recorded on the span and re-raised."""
        span = Span(
            run_id=self.run_id,
            ticket_id=self.ticket_id,
            trial=self.trial,
            turn=self.turn,
            role=role,
            kind=kind,
            name=name,
            started_at=datetime.now(UTC),
            **fields,
        )
        start = time.perf_counter()
        try:
            yield span
        except BaseException as exc:
            span.status = SpanStatus.ERROR
            span.error_type = type(exc).__name__
            span.error_message = str(exc)[:500]
            raise
        finally:
            span.duration_ms = round((time.perf_counter() - start) * 1000, 3)
            self.spans.append(span)
            if self._on_span is not None:
                self._on_span(span)

    def of_kind(self, kind: SpanKind) -> list[Span]:
        return [s for s in self.spans if s.kind is kind]
