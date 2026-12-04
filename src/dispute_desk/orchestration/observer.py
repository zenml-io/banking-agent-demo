"""Hooks for watching a run as it happens.

The pipeline calls these at each step. The default does nothing; the terminal
tracer in ``trace_view`` prints them. Observers must not raise and must not
change anything: they are for display only.
"""

from __future__ import annotations

from typing import Protocol

from pydantic import BaseModel

from dispute_desk.domain.enums import Role
from dispute_desk.telemetry.spans import Span


class RunObserver(Protocol):
    def on_turn(self, turn: int, customer_message: str) -> None: ...

    def on_role_start(self, role: Role, instruction: str | None) -> None: ...

    def on_span(self, span: Span) -> None: ...

    def on_role_output(self, role: Role, output: BaseModel) -> None: ...


class NullObserver:
    def on_turn(self, turn: int, customer_message: str) -> None:
        pass

    def on_role_start(self, role: Role, instruction: str | None) -> None:
        pass

    def on_span(self, span: Span) -> None:
        pass

    def on_role_output(self, role: Role, output: BaseModel) -> None:
        pass
