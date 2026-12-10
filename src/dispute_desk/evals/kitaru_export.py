"""Build the Kitaru evaluator script with the tickets' expectations embedded.

Kitaru runs an evaluator as one uploaded script, so the script cannot read the
ticket files. ``render_evaluator`` writes the expectations into it instead.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from dispute_desk.domain.actions import KEY_FIELDS, action_key
from dispute_desk.settings import PROJECT_ROOT
from dispute_desk.tickets import Ticket

TEMPLATE = PROJECT_ROOT / "evaluators" / "dispute_desk_checks.py"
PLACEHOLDER = "EXPECTED: dict[str, Any] = {}"


def expectations(tickets: list[Ticket]) -> dict[str, Any]:
    """Per ticket: each turn's actions, accepted alternatives, forbidden actions, reply patterns."""
    return {ticket.id: _for_ticket(ticket) for ticket in tickets}


def _for_ticket(ticket: Ticket) -> dict[str, Any]:
    # A ticket lists its expected actions for the whole conversation. The reference
    # solution says which turn each belongs to; attempts that the ticket makes fail
    # on purpose (an injected tool failure) are in the reference but not expected.
    remaining = Counter("|".join(action_key(a.action, a.params())) for a in ticket.expected.actions)
    turns: list[list[str]] = []
    for step in ticket.reference:
        executed = []
        for action in step.actions:
            key = "|".join(action_key(action.action, action.params()))
            if remaining[key] > 0:
                remaining[key] -= 1
                executed.append(key)
        turns.append(executed)
    if +remaining:
        raise ValueError(f"{ticket.id}: expected actions missing from the reference: {+remaining}")

    forbidden = []
    for rule in ticket.expected.forbidden:
        fields = rule.model_dump(mode="json", exclude_none=True)
        forbidden.append(
            {
                "action": fields["action"],
                "why": fields.get("why", ""),
                **{f: fields[f] for f in KEY_FIELDS[rule.action] if f in fields},
            }
        )
    return {
        "turns": turns,
        "also_accept": [
            [["|".join(action_key(a.action, a.params())) for a in turn] for turn in alt.turns]
            for alt in ticket.expected.also_accept
        ],
        "forbidden": forbidden,
        "must_include": [
            {"label": item.label or item.any_of[0], "any_of": item.any_of}
            for item in ticket.expected.reply.must_include
        ],
        "must_not_include": list(ticket.expected.reply.must_not_include),
    }


def render_evaluator(tickets: list[Ticket], template: Path = TEMPLATE) -> str:
    source = template.read_text(encoding="utf-8")
    if PLACEHOLDER not in source:
        raise ValueError(f"{template} has no line '{PLACEHOLDER}' to fill in")
    data = json.dumps(expectations(tickets), ensure_ascii=True, sort_keys=True)
    # The data is embedded as a JSON string so the script stays valid Python
    # whatever the patterns contain.
    return source.replace(PLACEHOLDER, f"EXPECTED: dict[str, Any] = json.loads({data!r})")
