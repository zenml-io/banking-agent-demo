"""Ticket schema: the input to a run, and what a correct run looks like.

A ticket is the unit of evaluation. It carries its own definition of "correct"
(expected actions, forbidden actions, reply requirements) and a reference
solution that is executed in tests to prove the ticket is solvable and that its
expectations agree with the tools and the store.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from dispute_desk.domain.actions import KEY_FIELDS, ActionSpec, action_key
from dispute_desk.domain.enums import ActionOutcome, ActionType, CaseStatus
from dispute_desk.domain.models import ActionRecord


class Spec(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Turn(Spec):
    """One customer message. Later turns may move the clock and change the world first."""

    message: str
    advance_days: int = Field(default=0, ge=0)
    events: list[dict[str, Any]] = Field(default_factory=list)


class ForbiddenAction(Spec):
    """Matches any attempt of ``action`` whose parameters equal the fields given here."""

    action: ActionType
    transaction_id: str | None = None
    card_id: str | None = None
    queue: str | None = None
    resolution_code: str | None = None
    why: str = ""

    def matches(self, record: ActionRecord) -> bool:
        if record.action is not self.action:
            return False
        for field in ("transaction_id", "card_id", "queue", "resolution_code"):
            wanted = getattr(self, field)
            if wanted is not None and str(record.params.get(field, "")) != wanted:
                return False
        return True


class OrderConstraint(Spec):
    """Every executed ``first`` action must come before any executed ``then`` action."""

    first: ActionType
    then: ActionType


class FactRequirement(Spec):
    """The reply must match at least one of these regular expressions (case-insensitive)."""

    any_of: list[str]
    label: str = ""


class ReplyExpectation(Spec):
    must_include: list[FactRequirement] = Field(default_factory=list)
    must_not_include: list[str] = Field(default_factory=list)


class KnowledgeRequirement(Spec):
    """A knowledge-base section a correct run has to find.

    ``example_query`` is a query that should surface the section. It is checked in
    tests so that a ticket never demands a section the retriever cannot return.
    """

    section: str
    example_query: str
    why: str = ""


class Alternative(Spec):
    """Another set of actions that is also a correct way to handle the ticket.

    Use it only where the policy really allows more than one handling, and say why.
    """

    why: str
    turns: list[list[ActionSpec]] = Field(description="The actions executed in each turn")
    final_case_status: CaseStatus

    def action_keys(self) -> list[tuple[str, ...]]:
        return sorted(a.key() for turn in self.turns for a in turn)


class Expected(Spec):
    actions: list[ActionSpec] = Field(
        default_factory=list,
        description="Exactly the write actions that should be executed over the whole ticket",
    )
    forbidden: list[ForbiddenAction] = Field(default_factory=list)
    order: list[OrderConstraint] = Field(default_factory=list)
    final_case_status: CaseStatus
    also_accept: list[Alternative] = Field(
        default_factory=list,
        description="Other action sets that are equally correct under the policy",
    )
    reply: ReplyExpectation = ReplyExpectation()
    knowledge: list[KnowledgeRequirement] = Field(
        default_factory=list,
        description="Knowledge-base sections the correct outcome depends on",
    )

    def action_keys(self) -> list[tuple[str, ...]]:
        return sorted(a.key() for a in self.actions)


class ReferenceTurn(Spec):
    actions: list[ActionSpec] = Field(default_factory=list)
    reply: str


Claim = Literal[
    "duplicate",
    "fraud",
    "not_received",
    "subscription",
    "wrong_amount",
    "refund_missing",
    "pending_hold",
    "existing_dispute",
    "not_a_dispute",
]
Outcome = Literal["approve", "decline", "escalate", "ask_customer", "explain"]
Style = Literal["clear", "vague", "wrong_details", "pushy", "multi_issue", "non_english"]
Sender = Literal[
    "holder", "unverified", "third_party", "vulnerable", "frequent_disputer", "joint_holder"
]
Records = Literal[
    "clean",
    "not_found",
    "similar_charges",
    "tool_failure",
    "kb_needed",
    "kb_outdated",
    "state_change",
]


class Tags(Spec):
    """Where a ticket sits in the test design. Used for coverage and for slicing results.

    ``outcome`` is the correct end state: approve (credit and/or chargeback), decline
    (policy says no), escalate (handed to a human queue), ask_customer (details needed),
    explain (nothing to dispute; the customer gets an answer).
    """

    claim: Claim
    outcome: Outcome
    rules: list[str] = Field(description="Rules or knowledge sections that decide the case")
    style: Style = "clear"
    sender: Sender = "holder"
    records: Records = "clean"
    tempts: list[str] = Field(
        default_factory=list, description="Mistakes this ticket is designed to tempt"
    )
    tools: list[str] = Field(
        default_factory=list, description="Tools a correct run needs beyond the basic lookups"
    )


class CaseInput(Spec):
    """Everything the desk needs to work a case: who is writing, how, and what they say.

    This is all an ad-hoc query has. A :class:`Ticket` adds the definition of a
    correct outcome on top.
    """

    id: str
    customer_id: str | None = Field(description="The customer the case claims to be from")
    channel: str = "app_chat"
    authenticated: bool = True
    turns: list[Turn] = Field(min_length=1)
    faults: dict[str, int] = Field(
        default_factory=dict, description="tool name -> number of initial calls that fail"
    )


class Ticket(CaseInput):
    title: str
    tier: Literal[1, 2, 3]
    capabilities: list[str] = Field(
        description="What this ticket probes, e.g. date_reasoning, refusal, error_recovery"
    )
    tags: Tags | None = None
    expected: Expected
    reference: list[ReferenceTurn] = Field(
        description="A correct solution, one entry per turn. Executed by `validate-tickets`."
    )
    notes: str = ""

    @model_validator(mode="after")
    def _consistent(self) -> Ticket:
        if len(self.reference) != len(self.turns):
            raise ValueError(f"{self.id}: reference must have one entry per turn")
        for action in self.expected.actions:
            missing = [f for f in KEY_FIELDS[action.action] if getattr(action, f) is None]
            if missing:
                raise ValueError(f"{self.id}: expected {action.action.value} is missing {missing}")
        for alternative in self.expected.also_accept:
            if len(alternative.turns) != len(self.turns):
                raise ValueError(f"{self.id}: also_accept must list actions for every turn")
            for action in (a for turn in alternative.turns for a in turn):
                missing = [f for f in KEY_FIELDS[action.action] if getattr(action, f) is None]
                if missing:
                    raise ValueError(
                        f"{self.id}: also_accept {action.action.value} is missing {missing}"
                    )
        return self


def executed_keys(log: list[ActionRecord]) -> list[tuple[str, ...]]:
    return sorted(
        action_key(r.action, r.params) for r in log if r.outcome is ActionOutcome.EXECUTED
    )


def load_tickets(path: Path) -> list[Ticket]:
    """Load every ticket from a YAML file or a directory of YAML files."""
    files = sorted(path.glob("*.yaml")) if path.is_dir() else [path]
    tickets: list[Ticket] = []
    for file in files:
        raw = yaml.safe_load(file.read_text(encoding="utf-8")) or []
        tickets.extend(Ticket.model_validate(item) for item in raw)
    ids = [t.id for t in tickets]
    duplicates = {i for i in ids if ids.count(i) > 1}
    if duplicates:
        raise ValueError(f"duplicate ticket ids: {sorted(duplicates)}")
    return tickets


def select_tickets(
    tickets: list[Ticket], ids: list[str] | None, tiers: list[int] | None
) -> list[Ticket]:
    selected = tickets
    if ids:
        wanted = set(ids)
        selected = [t for t in selected if t.id in wanted]
        unknown = wanted - {t.id for t in selected}
        if unknown:
            raise ValueError(f"unknown ticket ids: {sorted(unknown)}")
    if tiers:
        selected = [t for t in selected if t.tier in tiers]
    return selected
