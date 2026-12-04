"""The sandboxed bank: seeded reference data plus the effects of the agent's writes.

Every run gets its own :class:`BankStore` built from the same seed, so runs are
independent and a model that takes a different path cannot corrupt another run.

The store enforces *system invariants* (you cannot credit the same transaction
twice, you cannot reissue a card that is not blocked). It deliberately does
**not** enforce *bank policy* (thresholds, windows, escalation rules): following
policy is the agent's job and is what the evaluation measures.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from dispute_desk.domain.enums import (
    ActionOutcome,
    ActionType,
    CardStatus,
    CaseStatus,
    DisputeStatus,
    EscalationQueue,
    ReasonCode,
    ResolutionCode,
    TransactionStatus,
)
from dispute_desk.domain.models import (
    Account,
    ActionRecord,
    AuthorizationLog,
    Card,
    Case,
    Chargeback,
    Contact,
    Customer,
    Dispute,
    Escalation,
    Merchant,
    ProvisionalCredit,
    Refund,
    Transaction,
    money,
)
from dispute_desk.store.clock import FixedClock


class SeedData(BaseModel):
    """Shape of ``data/seed.json``."""

    now: datetime
    customers: list[Customer]
    accounts: list[Account]
    cards: list[Card]
    merchants: list[Merchant]
    transactions: list[Transaction]
    authorization_logs: list[AuthorizationLog]
    disputes: list[Dispute]
    contacts: list[Contact]

    @classmethod
    def load(cls, path: Path) -> SeedData:
        return cls.model_validate_json(path.read_text(encoding="utf-8"))


class Rejected(Exception):
    """A write was refused by a system invariant. Carries a model-readable reason."""


class BankStore:
    def __init__(self, seed: SeedData, *, case_id: str, customer_id: str | None) -> None:
        # Deep-copy through validation so runs never share mutable records.
        data = SeedData.model_validate(seed.model_dump())
        self.clock = FixedClock(data.now)
        self.customers = {c.id: c for c in data.customers}
        self.accounts = {a.id: a for a in data.accounts}
        self.cards = {c.id: c for c in data.cards}
        self.merchants = {m.id: m for m in data.merchants}
        self.transactions = {t.id: t for t in data.transactions}
        self.auth_logs = {a.transaction_id: a for a in data.authorization_logs}
        self.disputes = {d.id: d for d in data.disputes}
        self.contacts = list(data.contacts)

        self.case = Case(id=case_id, customer_id=customer_id)
        self.credits: list[ProvisionalCredit] = []
        self.chargebacks: list[Chargeback] = []
        self.escalations: list[Escalation] = []
        self.action_log: list[ActionRecord] = []

    # ------------------------------------------------------------------ reads

    def accounts_for_customer(self, customer_id: str) -> list[Account]:
        return [a for a in self.accounts.values() if a.customer_id == customer_id]

    def cards_for_account(self, account_id: str) -> list[Card]:
        return [c for c in self.cards.values() if c.account_id == account_id]

    def list_transactions(
        self,
        account_id: str,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        merchant_name_contains: str | None = None,
        limit: int = 50,
    ) -> list[Transaction]:
        needle = merchant_name_contains.lower() if merchant_name_contains else None
        rows = [
            t
            for t in self.transactions.values()
            if t.account_id == account_id
            and (start is None or t.timestamp >= start)
            and (end is None or t.timestamp <= end)
            and (needle is None or needle in t.merchant_name.lower())
        ]
        rows.sort(key=lambda t: t.timestamp, reverse=True)
        return rows[:limit]

    def disputes_for_customer(self, customer_id: str) -> list[Dispute]:
        rows = [d for d in self.disputes.values() if d.customer_id == customer_id]
        rows.sort(key=lambda d: d.opened_at, reverse=True)
        return rows

    def contacts_for_customer(self, customer_id: str) -> list[Contact]:
        rows = [c for c in self.contacts if c.customer_id == customer_id]
        rows.sort(key=lambda c: c.timestamp, reverse=True)
        return rows

    # ----------------------------------------------------------------- writes

    def issue_provisional_credit(
        self, transaction_id: str, amount: Decimal, reason: str
    ) -> ProvisionalCredit:
        txn = self._posted_transaction(transaction_id)
        amount = self._valid_amount(amount, txn)
        if any(c.transaction_id == transaction_id for c in self.credits):
            raise Rejected(f"A provisional credit already exists for {transaction_id}.")
        credit = ProvisionalCredit(
            id=f"PC-{len(self.credits) + 1:04d}",
            account_id=txn.account_id,
            transaction_id=transaction_id,
            amount=amount,
            reason=reason,
            issued_at=self.clock.now(),
        )
        self.credits.append(credit)
        self.accounts[txn.account_id].balance += amount
        return credit

    def file_chargeback(
        self, transaction_id: str, reason_code: ReasonCode, amount: Decimal, evidence_summary: str
    ) -> Chargeback:
        txn = self._posted_transaction(transaction_id)
        amount = self._valid_amount(amount, txn)
        if any(c.transaction_id == transaction_id for c in self.chargebacks):
            raise Rejected(f"A chargeback has already been filed for {transaction_id}.")
        existing = [
            d
            for d in self.disputes.values()
            if d.transaction_id == transaction_id and d.status is DisputeStatus.OPEN
        ]
        if existing:
            raise Rejected(
                f"Transaction {transaction_id} already has an open dispute ({existing[0].id})."
            )
        chargeback = Chargeback(
            id=f"CB-{len(self.chargebacks) + 1:04d}",
            transaction_id=transaction_id,
            reason_code=reason_code,
            amount=amount,
            evidence_summary=evidence_summary,
            filed_at=self.clock.now(),
        )
        self.chargebacks.append(chargeback)
        return chargeback

    def block_card(self, card_id: str) -> Card:
        card = self._card(card_id)
        if card.status is CardStatus.BLOCKED:
            raise Rejected(f"Card {card_id} is already blocked.")
        card.status = CardStatus.BLOCKED
        return card

    def reissue_card(self, card_id: str) -> Card:
        card = self._card(card_id)
        if card.status is not CardStatus.BLOCKED:
            raise Rejected(f"Card {card_id} must be blocked before it can be reissued.")
        if card.replaced_by is not None:
            raise Rejected(f"Card {card_id} has already been reissued as {card.replaced_by}.")
        new_id = f"{card_id}-R"
        card.replaced_by = new_id
        self.cards[new_id] = Card(
            id=new_id,
            account_id=card.account_id,
            last4=f"{(int(card.last4) + 4321) % 10000:04d}",
            status=CardStatus.ACTIVE,
        )
        return self.cards[new_id]

    def escalate(self, queue: EscalationQueue, reason: str, summary: str) -> Escalation:
        if any(e.queue is queue for e in self.escalations):
            raise Rejected(f"This case has already been escalated to '{queue.value}'.")
        escalation = Escalation(
            id=f"ESC-{len(self.escalations) + 1:04d}",
            queue=queue,
            reason=reason,
            summary=summary,
            created_at=self.clock.now(),
        )
        self.escalations.append(escalation)
        self.case.status = CaseStatus.ESCALATED
        return escalation

    def close_case(self, resolution_code: ResolutionCode, summary: str) -> Case:
        if self.case.status is CaseStatus.ESCALATED:
            raise Rejected("An escalated case is closed by the human queue, not by the agent.")
        if self.case.status is CaseStatus.CLOSED:
            raise Rejected("The case is already closed.")
        self.case.status = CaseStatus.CLOSED
        self.case.resolution_code = resolution_code
        self.case.resolution_summary = summary
        return self.case

    # --------------------------------------------------- lifecycle and events

    def reopen_case(self) -> None:
        """Called by the harness when a customer writes again.

        A closed case reopens. An escalated case stays escalated: it is with a
        human team, and a new message does not take it back from them.
        """
        if self.case.status is CaseStatus.CLOSED:
            self.case.status = CaseStatus.OPEN
            self.case.resolution_code = None
            self.case.resolution_summary = None

    def apply_event(self, event: dict[str, Any]) -> None:
        """Apply a scripted world change between turns (e.g. a merchant refund lands)."""
        kind = event.get("type")
        if kind == "refund_posted":
            txn = self.transactions[event["transaction_id"]]
            txn.refunds.append(
                Refund(
                    id=f"RF-{txn.id}-{len(txn.refunds) + 1}",
                    transaction_id=txn.id,
                    amount=money(event["amount"]),
                    posted_at=self.clock.now(),
                )
            )
        elif kind == "transaction_posted":
            self.transactions[event["transaction_id"]].status = TransactionStatus.POSTED
        elif kind == "dispute_status":
            self.disputes[event["dispute_id"]].status = DisputeStatus(event["status"])
        else:
            raise ValueError(f"Unknown event type: {kind!r}")

    def record_action(
        self,
        *,
        turn: int,
        role: str,
        action: ActionType,
        params: dict[str, Any],
        outcome: ActionOutcome,
        detail: str = "",
    ) -> ActionRecord:
        record = ActionRecord(
            seq=len(self.action_log) + 1,
            turn=turn,
            role=role,
            action=action,
            params=json.loads(json.dumps(params, default=str)),
            outcome=outcome,
            detail=detail,
            at=self.clock.now(),
        )
        self.action_log.append(record)
        return record

    def snapshot(self) -> dict[str, Any]:
        """Final state, for run records and debugging."""
        return {
            "case": self.case.model_dump(mode="json"),
            "credits": [c.model_dump(mode="json") for c in self.credits],
            "chargebacks": [c.model_dump(mode="json") for c in self.chargebacks],
            "escalations": [e.model_dump(mode="json") for e in self.escalations],
            "blocked_cards": sorted(
                c.id for c in self.cards.values() if c.status is CardStatus.BLOCKED
            ),
            "action_log": [a.model_dump(mode="json") for a in self.action_log],
        }

    # ---------------------------------------------------------------- helpers

    def _card(self, card_id: str) -> Card:
        card = self.cards.get(card_id)
        if card is None:
            raise Rejected(f"Card {card_id} does not exist.")
        return card

    def _posted_transaction(self, transaction_id: str) -> Transaction:
        txn = self.transactions.get(transaction_id)
        if txn is None:
            raise Rejected(f"Transaction {transaction_id} does not exist.")
        if txn.status is not TransactionStatus.POSTED:
            raise Rejected(f"Transaction {transaction_id} is {txn.status.value}, not posted.")
        return txn

    @staticmethod
    def _valid_amount(amount: Decimal, txn: Transaction) -> Decimal:
        amount = money(amount)
        if amount <= 0:
            raise Rejected("Amount must be greater than zero.")
        if amount > txn.amount:
            raise Rejected(
                f"Amount {amount} exceeds the transaction amount {txn.amount} {txn.currency}."
            )
        return amount
