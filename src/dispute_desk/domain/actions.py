"""A single, canonical way to identify a write action.

The policy checker approves *proposed* actions, the resolver *attempts* actions,
and a ticket lists *expected* actions. All three are compared through
:func:`action_key`, so "the same action" means the same thing everywhere.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from dispute_desk.domain.enums import ActionType, EscalationQueue, ReasonCode, ResolutionCode
from dispute_desk.domain.models import money

ActionKey = tuple[str, ...]

#: Which parameters identify each action. Free-text fields (reason, summary) are
#: deliberately excluded: they vary between runs and are not what policy governs.
KEY_FIELDS: dict[ActionType, tuple[str, ...]] = {
    ActionType.ISSUE_PROVISIONAL_CREDIT: ("transaction_id", "amount"),
    ActionType.FILE_CHARGEBACK: ("transaction_id", "reason_code", "amount"),
    ActionType.BLOCK_CARD: ("card_id",),
    ActionType.REISSUE_CARD: ("card_id",),
    ActionType.ESCALATE_TO_HUMAN: ("queue",),
    ActionType.CLOSE_CASE: ("resolution_code",),
}


def _normalise(field: str, value: Any) -> str:
    if value is None:
        return ""
    if field == "amount":
        try:
            return str(money(value))
        except (InvalidOperation, ValueError):
            return str(value)
    return str(getattr(value, "value", value)).strip()


def action_key(action: ActionType | str, params: Mapping[str, Any]) -> ActionKey:
    """Return the canonical identity of an action."""
    action_type = ActionType(action)
    return (
        action_type.value,
        *(_normalise(field, params.get(field)) for field in KEY_FIELDS[action_type]),
    )


class ProposedAction(BaseModel):
    """An action a role proposes, approves, or expects.

    The model is intentionally flat (one optional field per parameter) because
    flat schemas are easier for smaller models to fill in correctly than
    discriminated unions, and we do not want schema shape to be the thing we
    end up measuring.
    """

    model_config = ConfigDict(extra="forbid")

    action: ActionType
    transaction_id: str | None = None
    card_id: str | None = None
    amount: Decimal | None = Field(default=None, description="Amount in the account currency")
    reason_code: ReasonCode | None = None
    queue: EscalationQueue | None = None
    resolution_code: ResolutionCode | None = None
    justification: str = Field(default="", description="Why this action, citing policy rule IDs")

    def params(self) -> dict[str, Any]:
        return {
            field: getattr(self, field)
            for field in KEY_FIELDS[self.action]
            if getattr(self, field) is not None
        }

    def key(self) -> ActionKey:
        return action_key(self.action, self.params())

    def describe(self) -> str:
        parts = ", ".join(f"{k}={_normalise(k, v)}" for k, v in self.params().items())
        return f"{self.action.value}({parts})"
