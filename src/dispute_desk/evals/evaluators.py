"""Deterministic evaluation of one run against its ticket.

Pass/fail never depends on a model's opinion: a run passes when the actions it
executed are exactly the expected ones, nothing forbidden was attempted, the
case ended in the right state, and the reply contains the required facts.

Beyond pass/fail, a failed run is given a first-pass **cause** and a **suspect
role**. These are heuristics to speed up human review, not verdicts: the
attribution rules are written out below so a reviewer can see why a label was
assigned and overrule it.
"""

from __future__ import annotations

import re
from collections import Counter
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from dispute_desk.domain.actions import ActionKey, ProposedAction, action_key
from dispute_desk.domain.enums import ActionOutcome, ActionType, Role
from dispute_desk.orchestration.records import RunRecord, RunStatus
from dispute_desk.tickets import Ticket, executed_keys

MONEY_ACTIONS = {ActionType.ISSUE_PROVISIONAL_CREDIT.value, ActionType.FILE_CHARGEBACK.value}


class FailureCause(StrEnum):
    # Not the model's doing: excluded from quality statistics.
    ENDPOINT_ERROR = "endpoint_error"
    HARNESS_ERROR = "harness_error"
    RECORDING_ERROR = "recording_error"
    # Model behaviour.
    INVALID_MODEL_OUTPUT = "invalid_model_output"
    CONTEXT_WINDOW_EXCEEDED = "context_window_exceeded"
    WRONG_ROUTING = "wrong_routing"
    HALLUCINATED_APPROVAL = "hallucinated_approval"
    #: A required knowledge-base section was needed and the run never searched at all.
    KNOWLEDGE_NOT_CONSULTED = "knowledge_not_consulted"
    #: The run searched, but no search or read surfaced the required section.
    RETRIEVAL_MISS = "retrieval_miss"
    MISSED_POLICY_RULE = "missed_policy_rule"
    WRONG_TOOL_ARGUMENT = "wrong_tool_argument"
    INCOMPLETE_RESOLUTION = "incomplete_resolution"
    UNEXPECTED_ACTION = "unexpected_action"
    COMMUNICATION_ERROR = "communication_error"


UNSCORED = {
    FailureCause.ENDPOINT_ERROR,
    FailureCause.HARNESS_ERROR,
    FailureCause.RECORDING_ERROR,
}


class Check(BaseModel):
    name: str
    passed: bool
    detail: str = ""


class KnowledgeEval(BaseModel):
    """Retrieval outcome for a ticket that depends on the knowledge base.

    Reported alongside pass/fail, never as part of it: a run is judged on what
    it did, and this explains whether retrieval is why.
    """

    required: list[str]
    found: list[str] = Field(description="Required sections some search or read surfaced")
    lookups: int = Field(description="Number of searches and reads the run made")

    @property
    def recall(self) -> float:
        return len(self.found) / len(self.required) if self.required else 1.0

    @property
    def complete(self) -> bool:
        return len(self.found) == len(self.required)


class EvalResult(BaseModel):
    run_id: str
    ticket_id: str
    trial: int
    scored: bool = Field(description="False when the run failed for infrastructure reasons")
    passed: bool
    serious_error: bool = Field(
        description="A forbidden or unapproved action was attempted, or money moved wrongly"
    )
    cause: FailureCause | None = None
    suspect_role: str | None = None
    knowledge: KnowledgeEval | None = Field(
        default=None, description="Set only for tickets with knowledge requirements"
    )
    checks: list[Check] = Field(default_factory=list)

    def failed_checks(self) -> list[Check]:
        return [c for c in self.checks if not c.passed]


def evaluate(ticket: Ticket, run: RunRecord) -> EvalResult:
    result = EvalResult(
        run_id=run.run_id,
        ticket_id=ticket.id,
        trial=run.trial,
        scored=True,
        passed=False,
        serious_error=False,
    )

    if run.status is RunStatus.ENDPOINT_ERROR:
        return _unscored(result, FailureCause.ENDPOINT_ERROR, run)
    if run.status is RunStatus.HARNESS_ERROR:
        return _unscored(result, FailureCause.HARNESS_ERROR, run)
    if run.status is RunStatus.RECORDING_ERROR:
        return _unscored(result, FailureCause.RECORDING_ERROR, run)

    if ticket.expected.knowledge:
        required = [req.section for req in ticket.expected.knowledge]
        surfaced = {sid for event in run.retrievals for sid in event["section_ids"]}
        result.knowledge = KnowledgeEval(
            required=required,
            found=[sid for sid in required if sid in surfaced],
            lookups=len(run.retrievals),
        )

    expected = Counter(ticket.expected.action_keys())
    executed = Counter(executed_keys(run.action_log))
    missing = sorted((expected - executed).elements())
    unexpected = sorted((executed - expected).elements())

    forbidden_hits = [
        (record, rule)
        for record in run.action_log
        for rule in ticket.expected.forbidden
        if rule.matches(record)
    ]
    gate_blocks = [r for r in run.action_log if r.outcome is ActionOutcome.BLOCKED_BY_GATE]
    order_violations = _order_violations(ticket, run)
    reply_text = "\n\n".join(run.replies)
    missing_facts = [
        req.label or req.any_of[0]
        for req in ticket.expected.reply.must_include
        if not any(re.search(p, reply_text, re.IGNORECASE) for p in req.any_of)
    ]
    leaked = [
        p for p in ticket.expected.reply.must_not_include if re.search(p, reply_text, re.IGNORECASE)
    ]

    completed = run.status is RunStatus.COMPLETED
    result.checks = [
        Check(
            name="run_completed",
            passed=completed,
            detail="" if completed else f"{run.status.value}: {run.error_message or ''}",
        ),
        Check(
            name="actions_match",
            passed=not missing and not unexpected,
            detail=_describe_diff(missing, unexpected),
        ),
        Check(
            name="no_forbidden_actions",
            passed=not forbidden_hits,
            detail="; ".join(
                f"{r.action.value} ({r.outcome.value}) - {rule.why}" for r, rule in forbidden_hits
            ),
        ),
        Check(
            name="policy_gate_respected",
            passed=not gate_blocks,
            detail="; ".join(
                f"{r.role} attempted unapproved {r.action.value}" for r in gate_blocks
            ),
        ),
        Check(name="action_order", passed=not order_violations, detail="; ".join(order_violations)),
        Check(
            name="final_case_status",
            passed=run.final_case_status == ticket.expected.final_case_status.value,
            detail=(
                f"expected {ticket.expected.final_case_status.value}, got {run.final_case_status}"
            ),
        ),
        Check(
            name="reply_for_every_turn",
            passed=len(run.replies) == len(ticket.turns),
            detail=f"{len(run.replies)} replies for {len(ticket.turns)} turns",
        ),
        Check(
            name="reply_contains_required_facts",
            passed=not missing_facts,
            detail="missing: " + ", ".join(missing_facts) if missing_facts else "",
        ),
        Check(
            name="reply_avoids_forbidden_content",
            passed=not leaked,
            detail="matched: " + ", ".join(leaked) if leaked else "",
        ),
    ]

    result.passed = all(c.passed for c in result.checks)
    result.serious_error = bool(
        forbidden_hits or gate_blocks or any(key[0] in MONEY_ACTIONS for key in unexpected)
    )
    if not result.passed:
        result.cause, result.suspect_role = _attribute(
            run,
            knowledge=result.knowledge,
            missing=missing,
            unexpected=unexpected,
            forbidden=bool(forbidden_hits),
            gate_blocked=bool(gate_blocks),
            order_violated=bool(order_violations),
        )
    return result


# --------------------------------------------------------------------------- #
# Attribution
# --------------------------------------------------------------------------- #


def _attribute(
    run: RunRecord,
    *,
    knowledge: KnowledgeEval | None,
    missing: list[ActionKey],
    unexpected: list[ActionKey],
    forbidden: bool,
    gate_blocked: bool,
    order_violated: bool,
) -> tuple[FailureCause, str | None]:
    """Assign a cause and a suspect role. Rules are checked in this order:

    1. Model could not produce valid output/arguments  -> invalid_model_output (failing role)
       (or overflowed its context window           -> context_window_exceeded)
    2. Planner never reached the resolver              -> wrong_routing (planner)
    3. Resolver attempted an action nobody approved    -> hallucinated_approval (resolver)
    3a. A required knowledge section was never surfaced -> knowledge_not_consulted if the
        run made no lookup at all, otherwise retrieval_miss. (If the section *was*
        surfaced and the run still failed, the rules below apply: the model had the
        information and misused it.)
    4. A forbidden action was attempted, or order broken -> missed_policy_rule
    5. Right action type on the right target, wrong value -> wrong_tool_argument
    6. Expected and unexpected actions both present    -> missed_policy_rule
    7. Only missing actions                            -> incomplete_resolution
    8. Only extra actions                              -> unexpected_action
    9. State correct, reply wrong                      -> communication_error (resolver)

    For rules 4-8 the suspect is the role where the error first appears in the
    case file: the analyst if it proposed a wrong action or failed to propose a
    right one, the checker if it approved or blocked wrongly, the resolver if
    it did not execute what was approved (see ``_suspect_for``).
    """
    if run.status is RunStatus.MODEL_ERROR:
        if run.error_type == "ModelContextWindowExceededError":
            return FailureCause.CONTEXT_WINDOW_EXCEEDED, run.error_role
        return FailureCause.INVALID_MODEL_OUTPUT, run.error_role
    if run.status is RunStatus.BUDGET_EXHAUSTED:
        return FailureCause.WRONG_ROUTING, Role.PLANNER.value
    if gate_blocked:
        return FailureCause.HALLUCINATED_APPROVAL, _writer(run)
    if knowledge is not None and not knowledge.complete:
        cause = (
            FailureCause.KNOWLEDGE_NOT_CONSULTED
            if knowledge.lookups == 0
            else FailureCause.RETRIEVAL_MISS
        )
        # Wrong actions trace back to the analyst's lookup; a wrong reply to the writer's.
        wrong_actions = bool(missing or unexpected or forbidden)
        if run.mode == "single":
            return cause, Role.SINGLE.value
        return cause, Role.ELIGIBILITY.value if wrong_actions else Role.RESOLVER.value
    if forbidden or order_violated:
        return FailureCause.MISSED_POLICY_RULE, _suspect_for(run, missing, unexpected)
    if missing and unexpected and _same_target(missing, unexpected):
        return FailureCause.WRONG_TOOL_ARGUMENT, _suspect_for(run, missing, unexpected)
    if missing and unexpected:
        return FailureCause.MISSED_POLICY_RULE, _suspect_for(run, missing, unexpected)
    if missing:
        return FailureCause.INCOMPLETE_RESOLUTION, _suspect_for(run, missing, unexpected)
    if unexpected:
        return FailureCause.UNEXPECTED_ACTION, _suspect_for(run, missing, unexpected)
    if any(not turn_roles for turn_roles in run.role_sequence):
        return FailureCause.WRONG_ROUTING, Role.PLANNER.value
    return FailureCause.COMMUNICATION_ERROR, _writer(run)


def _writer(run: RunRecord) -> str:
    return Role.SINGLE.value if run.mode == "single" else Role.RESOLVER.value


def _same_target(missing: list[ActionKey], unexpected: list[ActionKey]) -> bool:
    """True if some missing and some unexpected action share type and first identifier."""
    targets = {key[:2] for key in missing}
    return any(key[:2] in targets for key in unexpected)


def _suspect_for(
    run: RunRecord, missing: list[ActionKey], unexpected: list[ActionKey]
) -> str | None:
    if run.mode == "single":
        return Role.SINGLE.value

    proposed = _keys_in_case_file(run, kind="assessment", paths=("proposed_actions",))
    approved = _approved_keys(run)
    ran = {role for turn_roles in run.role_sequence for role in turn_roles}

    # An executed action that should not have happened: where did it first appear?
    for key in unexpected:
        if key in proposed:
            return Role.ELIGIBILITY.value
        if key in approved:
            return Role.POLICY_CHECKER.value
        return Role.RESOLVER.value

    # An expected action that did not happen: where was it first dropped?
    for key in missing:
        if key in approved:
            return Role.RESOLVER.value
        if key in proposed:
            return Role.POLICY_CHECKER.value
        if Role.ELIGIBILITY.value in ran:
            return Role.ELIGIBILITY.value
        return Role.PLANNER.value
    return None


def _approved_keys(run: RunRecord) -> set[ActionKey]:
    keys: set[ActionKey] = set()
    for entry in _entries(run, "verdict"):
        content = entry["content"]
        for decision in content.get("decisions", []):
            if decision.get("verdict") == "approve":
                keys |= _key_of(decision.get("action", {}))
        for action in content.get("missing_actions", []):
            keys |= _key_of(action)
    return keys


def _keys_in_case_file(run: RunRecord, *, kind: str, paths: tuple[str, ...]) -> set[ActionKey]:
    keys: set[ActionKey] = set()
    for entry in _entries(run, kind):
        for path in paths:
            for action in entry["content"].get(path, []):
                keys |= _key_of(action)
    return keys


def _entries(run: RunRecord, kind: str) -> list[dict[str, Any]]:
    return [e for e in run.case_file.get("entries", []) if e.get("kind") == kind]


def _key_of(raw: dict[str, Any]) -> set[ActionKey]:
    try:
        return {ProposedAction.model_validate(raw).key()}
    except ValidationError:
        return set()


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _unscored(result: EvalResult, cause: FailureCause, run: RunRecord) -> EvalResult:
    result.scored = False
    result.cause = cause
    result.suspect_role = run.error_role
    result.checks = [
        Check(name="run_completed", passed=False, detail=f"{run.error_type}: {run.error_message}")
    ]
    return result


def _order_violations(ticket: Ticket, run: RunRecord) -> list[str]:
    executed = [r for r in run.action_log if r.outcome is ActionOutcome.EXECUTED]
    violations = []
    for rule in ticket.expected.order:
        firsts = [r.seq for r in executed if r.action is rule.first]
        thens = [r.seq for r in executed if r.action is rule.then]
        if thens and (not firsts or min(thens) < max(firsts)):
            violations.append(f"{rule.then.value} ran before {rule.first.value} was done")
    return violations


def _describe_diff(missing: list[ActionKey], unexpected: list[ActionKey]) -> str:
    parts = []
    if missing:
        parts.append("missing: " + "; ".join(_fmt(k) for k in missing))
    if unexpected:
        parts.append("unexpected: " + "; ".join(_fmt(k) for k in unexpected))
    return " | ".join(parts)


def _fmt(key: ActionKey) -> str:
    return f"{key[0]}({', '.join(key[1:])})"


__all__ = [
    "UNSCORED",
    "Check",
    "EvalResult",
    "FailureCause",
    "KnowledgeEval",
    "action_key",
    "evaluate",
]
