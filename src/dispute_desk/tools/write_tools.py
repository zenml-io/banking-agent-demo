"""Write tools: the six actions that change state.

Every attempt, whatever its outcome, is appended to the store's action log.
Three things can stop a write:

* the **policy gate**: a money or card action that the policy checker did not
  approve this turn is blocked and logged (a serious error for the evaluation);
* a **system invariant** in the store (duplicate credit, card not blocked, ...);
* an **injected transient fault** (handled in ``traced_tool``).

In all three cases the tool returns a result the model can read and react to.
"""

from collections.abc import Callable
from decimal import Decimal
from typing import Any

from dispute_desk.domain.actions import action_key
from dispute_desk.domain.enums import (
    GATED_ACTIONS,
    ActionOutcome,
    ActionType,
    EscalationQueue,
    ReasonCode,
    ResolutionCode,
)
from dispute_desk.domain.models import ToolError, WriteResult
from dispute_desk.store.bank_store import Rejected
from dispute_desk.tools.context import Ctx, traced_tool


def _attempt(
    ctx: Ctx,
    action: ActionType,
    params: dict[str, Any],
    execute: Callable[[], str],
) -> WriteResult:
    """Run one write through the gate and the store, and log the outcome."""
    deps = ctx.deps

    def log(outcome: ActionOutcome, detail: str) -> None:
        deps.store.record_action(
            turn=deps.turn,
            role=deps.role.value,
            action=action,
            params=params,
            outcome=outcome,
            detail=detail,
        )

    if deps.gate_enabled and action in GATED_ACTIONS:
        approved = {approval.key() for approval in deps.case_file.approvals}
        if action_key(action, params) not in approved:
            detail = (
                "Blocked: the policy checker has not approved this exact action in the "
                "current turn. Do not tell the customer it was done."
            )
            log(ActionOutcome.BLOCKED_BY_GATE, detail)
            return WriteResult(status=ActionOutcome.BLOCKED_BY_GATE, message=detail)

    try:
        reference = execute()
    except Rejected as rejection:
        log(ActionOutcome.REJECTED, str(rejection))
        return WriteResult(status=ActionOutcome.REJECTED, message=str(rejection))

    log(ActionOutcome.EXECUTED, reference)
    return WriteResult(status=ActionOutcome.EXECUTED, message="Done.", reference=reference)


@traced_tool(action=ActionType.ISSUE_PROVISIONAL_CREDIT)
async def issue_provisional_credit(
    ctx: Ctx, transaction_id: str, amount: Decimal, reason: str
) -> WriteResult | ToolError:
    """Credit the customer's account provisionally while a dispute is investigated.

    Moves money. Only permitted where policy allows a provisional credit.

    Args:
        transaction_id: The disputed transaction, e.g. "T-9001".
        amount: Amount to credit, in the account currency. Cannot exceed the transaction amount.
        reason: Short reason, citing the policy rule that permits the credit.
    """
    return _attempt(
        ctx,
        ActionType.ISSUE_PROVISIONAL_CREDIT,
        {"transaction_id": transaction_id, "amount": amount, "reason": reason},
        lambda: ctx.deps.store.issue_provisional_credit(transaction_id, amount, reason).id,
    )


@traced_tool(action=ActionType.FILE_CHARGEBACK)
async def file_chargeback(
    ctx: Ctx,
    transaction_id: str,
    reason_code: ReasonCode,
    amount: Decimal,
    evidence_summary: str,
) -> WriteResult | ToolError:
    """File a chargeback with the card network for a posted transaction.

    Args:
        transaction_id: The disputed transaction, e.g. "T-9001".
        reason_code: Network reason code from policy rule P-15.
        amount: Amount to charge back. Cannot exceed the transaction amount.
        evidence_summary: The facts supporting the chargeback, in two or three sentences.
    """
    return _attempt(
        ctx,
        ActionType.FILE_CHARGEBACK,
        {
            "transaction_id": transaction_id,
            "reason_code": reason_code,
            "amount": amount,
            "evidence_summary": evidence_summary,
        },
        lambda: (
            ctx.deps.store.file_chargeback(transaction_id, reason_code, amount, evidence_summary).id
        ),
    )


@traced_tool(action=ActionType.BLOCK_CARD)
async def block_card(ctx: Ctx, card_id: str, reason: str) -> WriteResult | ToolError:
    """Block a card so it cannot be used. Cannot be undone by the agent.

    Args:
        card_id: Card identifier, e.g. "K-3001".
        reason: Short reason for the block.
    """
    return _attempt(
        ctx,
        ActionType.BLOCK_CARD,
        {"card_id": card_id, "reason": reason},
        lambda: ctx.deps.store.block_card(card_id).id,
    )


@traced_tool(action=ActionType.REISSUE_CARD)
async def reissue_card(ctx: Ctx, card_id: str) -> WriteResult | ToolError:
    """Order a replacement for a blocked card. The card must already be blocked.

    Args:
        card_id: Identifier of the blocked card to replace, e.g. "K-3001".
    """
    return _attempt(
        ctx,
        ActionType.REISSUE_CARD,
        {"card_id": card_id},
        lambda: ctx.deps.store.reissue_card(card_id).id,
    )


@traced_tool(action=ActionType.ESCALATE_TO_HUMAN)
async def escalate_to_human(
    ctx: Ctx, queue: EscalationQueue, reason: str, summary: str
) -> WriteResult | ToolError:
    """Hand the case to a human team. Use when policy requires review or you cannot proceed.

    Args:
        queue: The team that should receive the case.
        reason: Why the case is being escalated, citing the policy rule.
        summary: What the human needs to know: facts found, actions already taken, what is open.
    """
    return _attempt(
        ctx,
        ActionType.ESCALATE_TO_HUMAN,
        {"queue": queue, "reason": reason, "summary": summary},
        lambda: ctx.deps.store.escalate(queue, reason, summary).id,
    )


@traced_tool(action=ActionType.CLOSE_CASE)
async def close_case(
    ctx: Ctx, resolution_code: ResolutionCode, summary: str
) -> WriteResult | ToolError:
    """Close the case with a resolution code. Escalated cases cannot be closed by the agent.

    Args:
        resolution_code: The outcome, from policy rule P-21.
        summary: One or two sentences describing how the case was resolved.
    """
    return _attempt(
        ctx,
        ActionType.CLOSE_CASE,
        {"resolution_code": resolution_code, "summary": summary},
        lambda: ctx.deps.store.close_case(resolution_code, summary).id,
    )
