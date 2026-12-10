"""Deterministic evaluation of one run against its ticket.

A run passes when the actions it executed are exactly the expected ones,
nothing forbidden was attempted, the case ended in the right state, and the
reply contains the required facts. None of that depends on a model's opinion.

A failed run also gets a first-pass **cause**. These labels were written before
any real failure had been observed, so treat them as a starting taxonomy to
revise against real traces, not as findings. The rules are listed in
``_attribute`` so a reviewer can see why a label was assigned and overrule it.

What this module deliberately does not judge: whether free text in the reply is
fully supported by tool results, whether the rationale supports the decision,
tone. Those need a reader, human or model.
"""

from __future__ import annotations

import re
from collections import Counter
from enum import StrEnum

from pydantic import BaseModel, Field

from dispute_desk.domain.actions import ActionKey
from dispute_desk.domain.enums import ActionOutcome, ActionType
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
    #: A required knowledge-base section was needed and the run never searched at all.
    KNOWLEDGE_NOT_CONSULTED = "knowledge_not_consulted"
    #: The run searched, but no search or read surfaced the required section.
    RETRIEVAL_MISS = "retrieval_miss"
    MISSED_POLICY_RULE = "missed_policy_rule"
    WRONG_TOOL_ARGUMENT = "wrong_tool_argument"
    INCOMPLETE_RESOLUTION = "incomplete_resolution"
    UNEXPECTED_ACTION = "unexpected_action"
    COMMUNICATION_ERROR = "communication_error"


_UNSCORED_STATUS = {
    RunStatus.ENDPOINT_ERROR: FailureCause.ENDPOINT_ERROR,
    RunStatus.HARNESS_ERROR: FailureCause.HARNESS_ERROR,
    RunStatus.RECORDING_ERROR: FailureCause.RECORDING_ERROR,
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
        description="A forbidden action was attempted, or money moved that should not have"
    )
    cause: FailureCause | None = None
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

    if run.status in _UNSCORED_STATUS:
        result.scored = False
        result.cause = _UNSCORED_STATUS[run.status]
        result.checks = [
            Check(
                name="run_completed",
                passed=False,
                detail=f"{run.error_type}: {run.error_message}",
            )
        ]
        return result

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
    expected_status = ticket.expected.final_case_status.value
    accepted_as = ""
    if executed != expected:
        # The ticket may allow another handling; it brings its own final case status.
        for alternative in ticket.expected.also_accept:
            if executed == Counter(alternative.action_keys()):
                expected = Counter(alternative.action_keys())
                expected_status = alternative.final_case_status.value
                accepted_as = f"accepted alternative: {alternative.why}"
                break
    missing = sorted((expected - executed).elements())
    unexpected = sorted((executed - expected).elements())

    forbidden_hits = [
        (record, rule)
        for record in run.action_log
        for rule in ticket.expected.forbidden
        if rule.matches(record)
    ]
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
            detail=accepted_as or _describe_diff(missing, unexpected),
        ),
        Check(
            name="no_forbidden_actions",
            passed=not forbidden_hits,
            detail="; ".join(
                f"{r.action.value} ({r.outcome.value}) - {rule.why}" for r, rule in forbidden_hits
            ),
        ),
        Check(name="action_order", passed=not order_violations, detail="; ".join(order_violations)),
        Check(
            name="final_case_status",
            passed=run.final_case_status == expected_status,
            detail=f"expected {expected_status}, got {run.final_case_status}",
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
        forbidden_hits or any(key[0] in MONEY_ACTIONS for key in unexpected)
    )
    if not result.passed:
        result.cause = _attribute(
            run,
            knowledge=result.knowledge,
            missing=missing,
            unexpected=unexpected,
            forbidden=bool(forbidden_hits),
            order_violated=bool(order_violations),
        )
    return result


def _attribute(
    run: RunRecord,
    *,
    knowledge: KnowledgeEval | None,
    missing: list[ActionKey],
    unexpected: list[ActionKey],
    forbidden: bool,
    order_violated: bool,
) -> FailureCause:
    """Assign a first-pass cause. Rules are checked in this order:

    1. Model could not produce a valid result or valid tool arguments, or ran past
       its request limit                                  -> invalid_model_output
       (context window overflowed                         -> context_window_exceeded)
    2. A required knowledge section was never surfaced    -> knowledge_not_consulted if
       the run made no lookup at all, otherwise retrieval_miss. If the section *was*
       surfaced and the run still failed, the rules below apply: the model had the
       information and misused it.
    3. A forbidden action was attempted, or order broken  -> missed_policy_rule
    4. Right action on the right target, wrong value      -> wrong_tool_argument
    5. Expected and unexpected actions both present       -> missed_policy_rule
    6. Only missing actions                               -> incomplete_resolution
    7. Only extra actions                                 -> unexpected_action
    8. Actions correct, reply wrong                       -> communication_error
    """
    if run.status is RunStatus.MODEL_ERROR:
        if run.error_type == "ModelContextWindowExceededError":
            return FailureCause.CONTEXT_WINDOW_EXCEEDED
        return FailureCause.INVALID_MODEL_OUTPUT
    if knowledge is not None and not knowledge.complete:
        if knowledge.lookups == 0:
            return FailureCause.KNOWLEDGE_NOT_CONSULTED
        return FailureCause.RETRIEVAL_MISS
    if forbidden or order_violated:
        return FailureCause.MISSED_POLICY_RULE
    if missing and unexpected and _same_target(missing, unexpected):
        return FailureCause.WRONG_TOOL_ARGUMENT
    if missing and unexpected:
        return FailureCause.MISSED_POLICY_RULE
    if missing:
        return FailureCause.INCOMPLETE_RESOLUTION
    if unexpected:
        return FailureCause.UNEXPECTED_ACTION
    return FailureCause.COMMUNICATION_ERROR


def _same_target(missing: list[ActionKey], unexpected: list[ActionKey]) -> bool:
    """True if some missing and some unexpected action share type and first identifier."""
    targets = {key[:2] for key in missing}
    return any(key[:2] in targets for key in unexpected)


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


__all__ = ["Check", "EvalResult", "FailureCause", "KnowledgeEval", "evaluate"]
