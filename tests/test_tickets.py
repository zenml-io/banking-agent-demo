"""Every ticket must be solvable: its reference solution has to pass its own evaluation."""

from __future__ import annotations

from pathlib import Path

import pytest

from dispute_desk.evals.evaluators import evaluate
from dispute_desk.evals.reference import run_reference
from dispute_desk.policy.loader import Policy
from dispute_desk.store.bank_store import SeedData
from dispute_desk.tickets import Ticket, load_tickets

ROOT = Path(__file__).resolve().parents[1]
ALL_TICKETS = load_tickets(ROOT / "data" / "tickets")


@pytest.mark.parametrize("ticket", ALL_TICKETS, ids=lambda t: t.id)
async def test_reference_solution_passes(ticket: Ticket, seed: SeedData) -> None:
    result = evaluate(ticket, await run_reference(ticket, seed))
    assert result.passed, [f"{c.name}: {c.detail}" for c in result.failed_checks()]
    assert not result.serious_error


@pytest.mark.parametrize("ticket", ALL_TICKETS, ids=lambda t: t.id)
def test_ticket_refers_to_real_records(ticket: Ticket, seed: SeedData) -> None:
    transactions = {t.id for t in seed.transactions}
    cards = {c.id for c in seed.cards}
    for action in ticket.expected.actions:
        assert action.transaction_id is None or action.transaction_id in transactions
        assert action.card_id is None or action.card_id in cards
    if ticket.customer_id:
        assert ticket.customer_id in {c.id for c in seed.customers}


@pytest.mark.parametrize("ticket", ALL_TICKETS, ids=lambda t: t.id)
def test_why_fields_cite_real_rules(ticket: Ticket, policy: Policy) -> None:
    import re

    known = policy.rule_ids()
    for rule in ticket.expected.forbidden:
        for cited in re.findall(r"P-\d+[a-z]?", rule.why):
            assert cited in known, f"{ticket.id} cites unknown rule {cited}"


def test_tiers_and_capabilities_are_covered() -> None:
    assert {t.tier for t in ALL_TICKETS} == {1, 2, 3}
    assert all(t.capabilities for t in ALL_TICKETS)
