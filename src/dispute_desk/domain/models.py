"""Typed records for the bank's data and for the actions the agent takes."""

from __future__ import annotations

from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from dispute_desk.domain.enums import (
    ActionOutcome,
    ActionType,
    AuthMethod,
    CardStatus,
    CaseStatus,
    DisputeStatus,
    EscalationQueue,
    MerchantStatus,
    ReasonCode,
    ResolutionCode,
    TransactionChannel,
    TransactionStatus,
)

CENT = Decimal("0.01")


def money(value: Decimal | float | int | str) -> Decimal:
    """Normalise an amount to two decimal places (half-up)."""
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


class Record(BaseModel):
    model_config = ConfigDict(frozen=False, extra="forbid")


# --------------------------------------------------------------------------- #
# Reference data (read by tools)
# --------------------------------------------------------------------------- #


class Customer(Record):
    id: str
    name: str
    language: str = Field(description="ISO 639-1 code of the customer's preferred language")
    vulnerable: bool = Field(description="True if the customer carries a vulnerability flag")
    customer_since: date


class Account(Record):
    id: str
    customer_id: str
    #: Other customers who hold this account jointly with ``customer_id``.
    joint_holder_ids: list[str] = Field(default_factory=list)
    currency: str
    balance: Decimal


class Card(Record):
    id: str
    account_id: str
    #: The customer this card was issued to (on a joint account, each holder has one).
    holder_customer_id: str | None = None
    last4: str
    status: CardStatus
    replaced_by: str | None = None


class Merchant(Record):
    id: str
    name: str
    category: str
    country: str
    status: MerchantStatus


class Refund(Record):
    id: str
    transaction_id: str
    amount: Decimal
    posted_at: datetime


class Transaction(Record):
    id: str
    account_id: str
    card_id: str
    merchant_id: str
    merchant_name: str
    amount: Decimal
    currency: str
    timestamp: datetime
    status: TransactionStatus
    channel: TransactionChannel
    description: str = ""
    expected_delivery_date: date | None = None
    refunds: list[Refund] = Field(default_factory=list)


class AuthorizationLog(Record):
    transaction_id: str
    method: AuthMethod
    device_known: bool | None = Field(
        default=None, description="Whether the device was previously used by this customer"
    )
    ip_country: str | None = None


class Dispute(Record):
    id: str
    transaction_id: str
    customer_id: str
    opened_at: datetime
    status: DisputeStatus
    reason_code: ReasonCode
    amount: Decimal


class Contact(Record):
    id: str
    customer_id: str
    timestamp: datetime
    channel: str
    summary: str


# --------------------------------------------------------------------------- #
# Effects (written by tools)
# --------------------------------------------------------------------------- #


class ProvisionalCredit(Record):
    id: str
    account_id: str
    transaction_id: str
    amount: Decimal
    reason: str
    issued_at: datetime


class Chargeback(Record):
    id: str
    transaction_id: str
    reason_code: ReasonCode
    amount: Decimal
    evidence_summary: str
    filed_at: datetime


class Escalation(Record):
    id: str
    queue: EscalationQueue
    reason: str
    summary: str
    created_at: datetime


class Case(Record):
    """The ticket's case record. One case per ticket run."""

    id: str
    customer_id: str | None
    status: CaseStatus = CaseStatus.OPEN
    resolution_code: ResolutionCode | None = None
    resolution_summary: str | None = None


class ActionRecord(Record):
    """One attempted write, whatever its outcome. The evaluators read this log."""

    seq: int
    turn: int
    action: ActionType
    params: dict[str, Any]
    outcome: ActionOutcome
    detail: str = ""
    at: datetime


class ToolError(Record):
    """Returned (not raised) by tools so the model can see and react to the problem."""

    error: str = Field(description="Machine-readable error code")
    message: str
    retryable: bool = False


class WriteResult(Record):
    status: ActionOutcome
    message: str
    reference: str | None = Field(default=None, description="Identifier of the created record")
