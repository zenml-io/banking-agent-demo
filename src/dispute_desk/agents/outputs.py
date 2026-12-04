"""Structured outputs: the contract between roles.

Each role returns one of these. The pipeline writes it to the case file, and
that entry is the only thing the next role sees of this role's work.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from dispute_desk.domain.actions import ProposedAction


class Output(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------------- planner


class NextStep(StrEnum):
    INVESTIGATOR = "investigator"
    ELIGIBILITY = "eligibility"
    POLICY_CHECKER = "policy_checker"
    RESOLVER = "resolver"


class PlannerDecision(Output):
    next_step: NextStep = Field(description="The specialist to hand the case to now")
    instruction: str = Field(
        description="What that specialist should do, specific to this case and this moment"
    )
    rationale: str = Field(description="One or two sentences on why this is the right next step")


# -------------------------------------------------------------- investigator


class Fact(Output):
    statement: str = Field(description="One verified fact, with the identifiers and values")
    source: str = Field(description="The tool call this came from, e.g. get_transaction(T-9001)")


class InvestigationFindings(Output):
    summary: str = Field(description="What the customer is asking for and what the records show")
    transactions_in_scope: list[str] = Field(
        default_factory=list, description="Ids of the transactions this ticket is about"
    )
    facts: list[Fact] = Field(default_factory=list)
    not_found: list[str] = Field(
        default_factory=list,
        description="Things the customer referred to that could not be found in the records",
    )
    customer_statements: list[str] = Field(
        default_factory=list,
        description="Relevant things the customer said that cannot be verified from records",
    )


# --------------------------------------------------------------- eligibility


class DisputeType(StrEnum):
    FRAUD = "fraud"
    DUPLICATE = "duplicate_charge"
    NOT_RECEIVED = "not_received"
    CANCELLED_RECURRING = "cancelled_recurring"
    WRONG_AMOUNT = "wrong_amount"
    CREDIT_NOT_PROCESSED = "credit_not_processed"
    NOT_A_DISPUTE = "not_a_dispute"
    UNKNOWN = "unknown"


class ItemAssessment(Output):
    transaction_id: str | None = Field(
        default=None, description="The transaction assessed, or null if none could be identified"
    )
    dispute_type: DisputeType
    outcome: Literal["eligible", "not_eligible", "needs_human_review", "cannot_assess"]
    rules_applied: list[str] = Field(description="Policy rule ids that decided this, e.g. P-03")
    reasoning: str = Field(
        description="The calculation or comparison behind the outcome, with dates and amounts"
    )


class EligibilityAssessment(Output):
    items: list[ItemAssessment]
    proposed_actions: list[ProposedAction] = Field(
        default_factory=list,
        description="Every action policy calls for, in the order they must be executed",
    )
    notes_for_reply: list[str] = Field(
        default_factory=list, description="Points the customer must be told"
    )


# ------------------------------------------------------------ policy checker


class ActionDecision(Output):
    action: ProposedAction
    verdict: Literal["approve", "block"]
    rule_ids: list[str] = Field(description="Policy rules that support the verdict")
    reason: str


class PolicyVerdict(Output):
    decisions: list[ActionDecision] = Field(
        description="One decision for every proposed action, in the proposed order"
    )
    missing_actions: list[ProposedAction] = Field(
        default_factory=list,
        description="Actions policy requires that were not proposed. These count as approved.",
    )
    summary: str

    def approved_actions(self) -> list[ProposedAction]:
        approved = [d.action for d in self.decisions if d.verdict == "approve"]
        return [*approved, *self.missing_actions]


# ------------------------------------------------------------------ resolver


class Resolution(Output):
    customer_message: str = Field(description="The full reply to send to the customer")
    actions_confirmed: list[str] = Field(
        default_factory=list,
        description="Each action a tool confirmed as executed, with its reference",
    )
    actions_not_completed: list[str] = Field(
        default_factory=list,
        description="Each approved action that was not completed, and why",
    )
