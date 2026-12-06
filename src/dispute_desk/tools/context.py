"""Run-scoped dependencies injected into every tool call, plus tool instrumentation."""

import functools
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, ParamSpec, TypeVar

from pydantic_ai import RunContext
from pydantic_core import to_json

from dispute_desk.domain.enums import ActionOutcome, ActionType
from dispute_desk.domain.models import ToolError
from dispute_desk.knowledge.base import KnowledgeBase
from dispute_desk.store.bank_store import BankStore
from dispute_desk.telemetry.spans import SpanKind, SpanRecorder

P = ParamSpec("P")
R = TypeVar("R")


@dataclass
class FaultPlan:
    """Scripted transient failures: ``{"block_card": 1}`` fails the first call only."""

    remaining: dict[str, int] = field(default_factory=dict)

    def should_fail(self, tool_name: str) -> bool:
        left = self.remaining.get(tool_name, 0)
        if left > 0:
            self.remaining[tool_name] = left - 1
            return True
        return False


@dataclass
class RetrievalEvent:
    """One knowledge-base lookup: what was asked and which sections came back."""

    turn: int
    kind: str  # "search" or "read"
    query: str
    section_ids: list[str]


@dataclass
class DeskDeps:
    """Everything a tool needs. One instance per run; ``turn`` advances with the
    conversation."""

    store: BankStore
    recorder: SpanRecorder
    turn: int = 1
    faults: FaultPlan = field(default_factory=FaultPlan)
    knowledge: KnowledgeBase = field(default_factory=lambda: KnowledgeBase([]))
    retrievals: list[RetrievalEvent] = field(default_factory=list)


Ctx = RunContext[DeskDeps]


def traced_tool(
    *, action: ActionType | None = None
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R | ToolError]]]:
    """Wrap a tool so every call is recorded as a span and can be fault-injected.

    ``action`` marks a write tool; an injected failure on a write is also
    written to the action log so evaluators can see the attempt.
    """

    def decorator(func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R | ToolError]]:
        tool_name = func.__name__

        @functools.wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R | ToolError:
            ctx: Ctx = args[0]  # type: ignore[assignment]
            deps = ctx.deps
            with deps.recorder.span(
                kind=SpanKind.TOOL_CALL,
                name=tool_name,
                attributes={"arguments": _jsonable(kwargs)},
            ) as span:
                if deps.faults.should_fail(tool_name):
                    span.attributes["injected_fault"] = True
                    if action is not None:
                        deps.store.record_action(
                            turn=deps.turn,
                            action=action,
                            params=_jsonable(kwargs),
                            outcome=ActionOutcome.FAILED_TRANSIENT,
                            detail="injected transient failure",
                        )
                    return ToolError(
                        error="temporarily_unavailable",
                        message=f"{tool_name} is temporarily unavailable. The call did not run.",
                        retryable=True,
                    )
                result = await func(*args, **kwargs)
                if isinstance(result, ToolError):
                    span.attributes["tool_error"] = result.error
                span.attributes["result"] = preview(result)
                return result

        return wrapper

    return decorator


def preview(value: Any, limit: int | None = None) -> str:
    """A compact JSON rendering of a tool result, for traces. Complete unless ``limit`` is set."""
    text = to_json(value, exclude_none=True).decode()
    if limit is None or len(text) <= limit:
        return text
    return f"{text[:limit]}... [{len(text) - limit} more chars]"


def _jsonable(kwargs: dict[str, Any]) -> dict[str, Any]:
    return {
        k: (v if isinstance(v, (int, float, bool, type(None))) else str(v))
        for k, v in kwargs.items()
    }
