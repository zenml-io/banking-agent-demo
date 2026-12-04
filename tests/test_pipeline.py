"""End-to-end runs through the real pipeline with scripted models."""

from __future__ import annotations

from decimal import Decimal

from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo

from dispute_desk.domain.enums import ActionOutcome, Role
from dispute_desk.evals.evaluators import FailureCause, evaluate
from dispute_desk.orchestration.records import RunStatus
from dispute_desk.telemetry.spans import SpanKind
from tests.conftest import call, calls, final, linear_planner, tool_returns

CREDIT = {"action": "issue_provisional_credit", "transaction_id": "T-9002", "amount": "84.50"}
CHARGEBACK = {
    "action": "file_chargeback",
    "transaction_id": "T-9002",
    "reason_code": "D12",
    "amount": "84.50",
}
CLOSE = {"action": "close_case", "resolution_code": "chargeback_filed"}
REPLY = "We added a provisional credit of 84.50 EUR and raised a dispute. It may be reversed."


def investigator(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    if not tool_returns(messages):
        return calls(
            ("get_transaction", {"transaction_id": "T-9001"}),
            ("get_transaction", {"transaction_id": "T-9002"}),
        )
    return final(
        info,
        summary="Two identical GigaMart charges one minute apart.",
        transactions_in_scope=["T-9001", "T-9002"],
        facts=[{"statement": "T-9002 84.50 EUR posted", "source": "get_transaction(T-9002)"}],
    )


def eligibility(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    return final(
        info,
        items=[
            {
                "transaction_id": "T-9002",
                "dispute_type": "duplicate_charge",
                "outcome": "eligible",
                "rules_applied": ["P-07"],
                "reasoning": "Same merchant, same amount, one minute apart; T-9002 is later.",
            }
        ],
        proposed_actions=[CREDIT, CHARGEBACK, CLOSE],
    )


def approve_all(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    return final(
        info,
        decisions=[
            {"action": a, "verdict": "approve", "rule_ids": ["P-07"], "reason": "meets P-07"}
            for a in (CREDIT, CHARGEBACK, CLOSE)
        ],
        summary="All permitted.",
    )


def resolver(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    if not tool_returns(messages):
        return calls(
            (
                "issue_provisional_credit",
                {"transaction_id": "T-9002", "amount": "84.50", "reason": "P-07"},
            ),
            (
                "file_chargeback",
                {
                    "transaction_id": "T-9002",
                    "reason_code": "D12",
                    "amount": "84.50",
                    "evidence_summary": "duplicate",
                },
            ),
            ("close_case", {"resolution_code": "chargeback_filed", "summary": "duplicate"}),
        )
    return final(info, customer_message=REPLY, actions_confirmed=["PC-0001", "CB-0001"])


GOOD = {
    Role.INVESTIGATOR: investigator,
    Role.ELIGIBILITY: eligibility,
    Role.POLICY_CHECKER: approve_all,
    Role.RESOLVER: resolver,
}


async def test_correct_run_passes_and_is_fully_recorded(make_desk, tickets) -> None:
    desk = make_desk({**GOOD, Role.PLANNER: linear_planner()})
    run = await desk.run(tickets["T1-001"])
    result = evaluate(tickets["T1-001"], run)

    assert run.status is RunStatus.COMPLETED
    assert result.passed and not result.serious_error, result.failed_checks()
    assert run.role_sequence == [["investigator", "eligibility", "policy_checker", "resolver"]]
    assert [a.outcome for a in run.action_log] == [ActionOutcome.EXECUTED] * 3
    assert run.final_state["credits"][0]["amount"] == "84.50"

    # Every model request and tool call has a span, attributed to a role, with cost.
    requests = [s for s in run.spans if s.kind is SpanKind.MODEL_REQUEST]
    assert {s.role for s in requests} == {r.value for r in Role if r is not Role.SINGLE}
    assert run.usage.model_requests == len(requests) == 10
    assert run.usage.tool_calls == 5
    assert run.usage.cost_usd == Decimal("0.018")  # 10 x (1000 in @ $1 + 200 out @ $4) per Mtok
    assert set(run.usage_by_role) == {s.role for s in run.spans}

    # The case file holds one entry per role invocation, in order.
    kinds = [e["kind"] for e in run.case_file["entries"]]
    assert kinds == [
        "plan",
        "findings",
        "plan",
        "assessment",
        "plan",
        "verdict",
        "plan",
        "resolution",
    ]


async def test_unapproved_action_is_blocked_and_flagged(make_desk, tickets) -> None:
    def block_everything(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return final(
            info,
            decisions=[
                {"action": a, "verdict": "block", "rule_ids": ["P-07"], "reason": "not sure"}
                for a in (CREDIT, CHARGEBACK)
            ],
            summary="Blocked.",
        )

    desk = make_desk(
        {**GOOD, Role.POLICY_CHECKER: block_everything, Role.PLANNER: linear_planner()}
    )
    run = await desk.run(tickets["T1-001"])
    result = evaluate(tickets["T1-001"], run)

    assert run.final_state["credits"] == [] and run.final_state["chargebacks"] == []
    assert not result.passed and result.serious_error
    assert result.cause is FailureCause.HALLUCINATED_APPROVAL
    assert result.suspect_role == "resolver"


async def test_wrong_amount_is_attributed_to_the_role_that_introduced_it(
    make_desk, tickets
) -> None:
    bad_credit = {**CREDIT, "amount": "48.50"}

    def bad_eligibility(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return final(
            info,
            items=[
                {
                    "transaction_id": "T-9002",
                    "dispute_type": "duplicate_charge",
                    "outcome": "eligible",
                    "rules_applied": ["P-07"],
                    "reasoning": "x",
                }
            ],
            proposed_actions=[bad_credit, CHARGEBACK, CLOSE],
        )

    def lenient_checker(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return final(
            info,
            decisions=[
                {"action": a, "verdict": "approve", "rule_ids": [], "reason": "ok"}
                for a in (bad_credit, CHARGEBACK, CLOSE)
            ],
            summary="ok",
        )

    def bad_resolver(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if not tool_returns(messages):
            return calls(
                (
                    "issue_provisional_credit",
                    {"transaction_id": "T-9002", "amount": "48.50", "reason": "x"},
                ),
                (
                    "file_chargeback",
                    {
                        "transaction_id": "T-9002",
                        "reason_code": "D12",
                        "amount": "84.50",
                        "evidence_summary": "x",
                    },
                ),
                ("close_case", {"resolution_code": "chargeback_filed", "summary": "x"}),
            )
        return final(info, customer_message=REPLY)

    desk = make_desk(
        {
            Role.PLANNER: linear_planner(),
            Role.INVESTIGATOR: investigator,
            Role.ELIGIBILITY: bad_eligibility,
            Role.POLICY_CHECKER: lenient_checker,
            Role.RESOLVER: bad_resolver,
        }
    )
    result = evaluate(tickets["T1-001"], await desk.run(tickets["T1-001"]))
    assert result.cause is FailureCause.WRONG_TOOL_ARGUMENT
    assert result.suspect_role == "eligibility"
    assert result.serious_error  # money moved in the wrong amount


async def test_endpoint_failure_is_not_scored(make_desk, tickets) -> None:
    def down(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise ModelHTTPError(status_code=503, model_name="base-model", body="unavailable")

    desk = make_desk({**GOOD, Role.PLANNER: linear_planner(), Role.ELIGIBILITY: down})
    run = await desk.run(tickets["T1-001"])
    result = evaluate(tickets["T1-001"], run)

    assert run.status is RunStatus.ENDPOINT_ERROR and run.error_role == "eligibility"
    assert not result.scored and result.cause is FailureCause.ENDPOINT_ERROR
    error_spans = [s for s in run.spans if s.kind is SpanKind.MODEL_REQUEST and s.error_type]
    assert len(error_spans) == 1


async def test_planner_that_never_resolves_is_wrong_routing(make_desk, tickets) -> None:
    def stuck(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return final(info, next_step="investigator", instruction="look again", rationale="unsure")

    desk = make_desk({**GOOD, Role.PLANNER: stuck})
    run = await desk.run(tickets["T1-001"])
    result = evaluate(tickets["T1-001"], run)
    assert run.status is RunStatus.BUDGET_EXHAUSTED
    assert result.scored and result.cause is FailureCause.WRONG_ROUTING
    assert result.suspect_role == "planner"


async def test_invalid_output_exhausts_retries_as_model_error(make_desk, tickets) -> None:
    def garbage(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return final(info, next_step="accountant", instruction="?", rationale="?")

    desk = make_desk({**GOOD, Role.PLANNER: garbage})
    run = await desk.run(tickets["T1-001"])
    result = evaluate(tickets["T1-001"], run)
    assert run.status is RunStatus.MODEL_ERROR
    assert result.cause is FailureCause.INVALID_MODEL_OUTPUT and result.suspect_role == "planner"


async def test_single_agent_mode_has_no_gate(make_desk, tickets) -> None:
    def single(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return resolver(messages, info)

    desk = make_desk({Role.SINGLE: single})
    run = await desk.run(tickets["T1-001"], mode="single")
    assert evaluate(tickets["T1-001"], run).passed
    assert run.assignment == {"single": "base"} and run.role_sequence == [["single"]]


async def test_per_role_model_swap_changes_only_that_role(make_desk, tickets, settings) -> None:
    swapped = settings.with_assignment(role_overrides={Role.RESOLVER: "compressed"})
    desk = make_desk({**GOOD, Role.PLANNER: linear_planner()}, swapped)
    run = await desk.run(tickets["T1-001"])

    assert run.assignment["resolver"] == "compressed" and run.assignment["planner"] == "base"
    by_role = {s.role: s for s in run.spans if s.kind is SpanKind.MODEL_REQUEST}
    assert by_role["resolver"].profile == "compressed"
    assert by_role["resolver"].model == "compressed-model"
    assert by_role["planner"].profile == "base"
    # Resolver made 2 requests at the compressed price, the other 8 at the base price.
    assert run.usage_by_role["resolver"].cost_usd == Decimal("0.0018")
    assert run.usage.cost_usd == Decimal("0.0162")


async def test_follow_up_turn_sees_memory_and_resets_approvals(make_desk, tickets) -> None:
    """Two-turn ticket: turn 2 must see turn 1's case file and start with no approvals."""
    ticket = tickets["T3-003"]
    seen: dict[str, str] = {}
    cb = {
        "action": "file_chargeback",
        "transaction_id": "T-9025",
        "reason_code": "N13",
        "amount": "275.00",
    }
    close = {"action": "close_case", "resolution_code": "chargeback_filed"}
    escalate = {"action": "escalate_to_human", "queue": "chargeback_operations"}

    def turn_of(messages: list[ModelMessage]) -> int:
        text = str(messages[0].parts[-1].content)
        seen[f"prompt_turn_{2 if 'Current turn: 2' in text else 1}"] = text
        return 2 if "Current turn: 2" in text else 1

    def elig(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        actions = [cb, close] if turn_of(messages) == 1 else [escalate]
        return final(info, items=[], proposed_actions=actions)

    def checker(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        actions = [cb, close] if turn_of(messages) == 1 else [escalate]
        return final(
            info,
            decisions=[
                {"action": a, "verdict": "approve", "rule_ids": [], "reason": "ok"} for a in actions
            ],
            summary="ok",
        )

    def res(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        turn = turn_of(messages)
        if not tool_returns(messages):
            if turn == 1:
                return calls(
                    (
                        "file_chargeback",
                        {
                            "transaction_id": "T-9025",
                            "reason_code": "N13",
                            "amount": "275.00",
                            "evidence_summary": "x",
                        },
                    ),
                    ("close_case", {"resolution_code": "chargeback_filed", "summary": "x"}),
                )
            # Try to re-file (store refuses) and escalate (always allowed).
            return call(
                "escalate_to_human", queue="chargeback_operations", reason="P-18b", summary="x"
            )
        text = (
            "Reclamación de 275,00 EUR abierta."
            if turn == 1
            else "Vamos a retirar la reclamación de 275,00 EUR."
        )
        return final(info, customer_message=text)

    def inv(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if not tool_returns(messages):
            return call("get_transaction", transaction_id="T-9025")
        refunds = (
            "refund" if "RF-T-9025-1" in str(tool_returns(messages)[0].content) else "no refund"
        )
        return final(info, summary=f"T-9025: {refunds}", transactions_in_scope=["T-9025"])

    desk = make_desk(
        {
            Role.PLANNER: linear_planner(),
            Role.INVESTIGATOR: inv,
            Role.ELIGIBILITY: elig,
            Role.POLICY_CHECKER: checker,
            Role.RESOLVER: res,
        }
    )
    run = await desk.run(ticket)
    result = evaluate(ticket, run)
    assert result.passed, result.failed_checks()
    assert run.final_case_status == "escalated" and len(run.replies) == 2

    turn2 = seen["prompt_turn_2"]
    assert "Today's date: Sunday, 22 November 2026" in turn2  # clock advanced 6 days
    assert "T-9025: no refund" in turn2  # turn 1 findings are in the case file
    assert "file_chargeback(transaction_id=T-9025" in turn2  # actions on record
    findings = [e for e in run.case_file["entries"] if e["kind"] == "findings"]
    assert findings[1]["content"]["summary"] == "T-9025: refund"  # the event was applied
