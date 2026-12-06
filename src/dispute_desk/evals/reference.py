"""Execute a ticket's reference solution, with no model involved.

This is how tickets are tested. If the reference solution, run through the real
tools against the real seed data, does not pass the ticket's own evaluation,
then the ticket is wrong (bad expectation, bad identifier, an action the store
refuses), and any model result on it would be meaningless. ``validate-tickets``
and the test suite run this for every ticket.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any

from dispute_desk.domain.actions import ActionSpec
from dispute_desk.domain.enums import ActionType
from dispute_desk.domain.models import ToolError
from dispute_desk.evals.evaluators import EvalResult, evaluate
from dispute_desk.orchestration.records import RunRecord
from dispute_desk.store.bank_store import BankStore, SeedData
from dispute_desk.telemetry.spans import SpanRecorder
from dispute_desk.tickets import Ticket
from dispute_desk.tools import write_tools as w
from dispute_desk.tools.context import DeskDeps, FaultPlan

_NOTE = "reference solution"


#: Each write tool, with filler for its free-text arguments (which are not part
#: of an action's identity and so are absent from the reference solution).
_TOOLS: dict[ActionType, tuple[Callable[..., Awaitable[Any]], dict[str, str]]] = {
    ActionType.ISSUE_PROVISIONAL_CREDIT: (w.issue_provisional_credit, {"reason": _NOTE}),
    ActionType.FILE_CHARGEBACK: (w.file_chargeback, {"evidence_summary": _NOTE}),
    ActionType.BLOCK_CARD: (w.block_card, {"reason": _NOTE}),
    ActionType.REISSUE_CARD: (w.reissue_card, {}),
    ActionType.ESCALATE_TO_HUMAN: (w.escalate_to_human, {"reason": _NOTE, "summary": _NOTE}),
    ActionType.CLOSE_CASE: (w.close_case, {"summary": _NOTE}),
}


async def _call(ctx: Any, action: ActionSpec) -> Any:
    tool, filler = _TOOLS[action.action]
    return await tool(ctx, **action.params(), **filler)


async def run_reference(ticket: Ticket, seed: SeedData) -> RunRecord:
    store = BankStore(seed, case_id=f"CASE-{ticket.id}", customer_id=ticket.customer_id)
    deps = DeskDeps(
        store=store,
        recorder=SpanRecorder(run_id="reference", ticket_id=ticket.id, trial=0),
        faults=FaultPlan(dict(ticket.faults)),
    )
    ctx = SimpleNamespace(deps=deps)
    record = RunRecord(
        run_id="reference", ticket_id=ticket.id, trial=0, profile="reference", model="none"
    )

    for index, (turn, solution) in enumerate(zip(ticket.turns, ticket.reference, strict=True), 1):
        if index > 1:
            store.clock.advance(days=turn.advance_days)
            for event in turn.events:
                store.apply_event(event)
        deps.turn = index
        for action in solution.actions:
            result = await _call(ctx, action)
            if isinstance(result, ToolError) and result.retryable:  # P-23: retry once
                result = await _call(ctx, action)
        record.replies.append(solution.reply)

    record.action_log = list(store.action_log)
    record.final_case_status = store.case.status.value
    record.final_state = store.snapshot()
    return record


def validate_ticket(ticket: Ticket, seed: SeedData) -> EvalResult:
    return evaluate(ticket, asyncio.run(run_reference(ticket, seed)))
