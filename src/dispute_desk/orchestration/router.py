"""Arrival-time hybrid model routing for card-dispute tickets.

Routes routine disputes to the compressed model (``compressed`` profile) and
escalates higher-risk cases (unauthenticated channels, non-English messages,
or high-value claims >= 350 EUR) to the full baseline model (``base`` profile).
"""

from __future__ import annotations

import re

from dispute_desk.tickets import CaseInput

HIGH_VALUE_THRESHOLD_EUR = 350.0

_NON_ENGLISH_RE = re.compile(
    r"\b("
    r"guten tag|sehr geehrte|ich habe|meine karte|bitte|abbuchung|"
    r"rückbuchung|nicht autorisiert|hola|buenos días|buenas tardes|"
    r"mi tarjeta|me han cobrado|reembolso|devolución|por favor|no reconozco"
    r")\b",
    re.IGNORECASE,
)

_AMOUNT_RE = re.compile(
    r"(?:€|eur|euros?\s*)?\b(\d{3,4}(?:[.,]\d{2})?)\s*(?:€|eur|euros?)\b"
    r"|(?:€|eur)\s*(\d{3,4}(?:[.,]\d{2})?)",
    re.IGNORECASE,
)


def select_routed_profile(case: CaseInput) -> tuple[str, str]:
    """Return ``(profile_name, reason)`` for a ticket based strictly on arrival inputs."""
    if not case.authenticated:
        return "base", "unauthenticated"
    opening = case.turns[0].message if case.turns else ""
    if _NON_ENGLISH_RE.search(opening):
        return "base", "non_english"
    for match in _AMOUNT_RE.finditer(opening):
        raw = (match.group(1) or match.group(2)).replace(",", ".")
        if float(raw) >= HIGH_VALUE_THRESHOLD_EUR:
            return "base", "high_value"
    return "compressed", "routine"
