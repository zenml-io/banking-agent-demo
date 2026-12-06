"""Hooks for watching a run as it happens.

The desk calls these at each step. The default does nothing; the terminal
tracer in ``trace_view`` prints them. Observers are for display only: they must
not raise and must not change anything.
"""

from __future__ import annotations

from typing import Protocol

from dispute_desk.agents.outputs import Resolution
from dispute_desk.telemetry.spans import Span


class RunObserver(Protocol):
    def on_turn(self, turn: int, customer_message: str) -> None: ...

    def on_span(self, span: Span) -> None: ...

    def on_resolution(self, turn: int, resolution: Resolution) -> None: ...


class NullObserver:
    def on_turn(self, turn: int, customer_message: str) -> None:
        pass

    def on_span(self, span: Span) -> None:
        pass

    def on_resolution(self, turn: int, resolution: Resolution) -> None:
        pass
