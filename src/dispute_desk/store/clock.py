"""A controllable clock, so date-based policy rules are deterministic."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


class FixedClock:
    """Returns a fixed "now" that only moves when a ticket turn advances it."""

    def __init__(self, now: datetime) -> None:
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance(self, *, days: int = 0, hours: int = 0) -> None:
        self._now += timedelta(days=days, hours=hours)
