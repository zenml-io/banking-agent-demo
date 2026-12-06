"""End-to-end runs through the real desk with a scripted model."""

from __future__ import annotations

from decimal import Decimal

from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo

from dispute_desk.domain.enums import ActionOutcome
from dispute_desk.evals.evaluators import FailureCause, evaluate
from dispute_desk.orchestration.records import RunStatus
from dispute_desk.telemetry.spans import SpanKind
from tests.conftest import calls, current_turn, final, scripted, tool_returns, user_prompts

LOOKUP = [
    ("list_transactions", {"account_id": "A-2001", "merchant_name_contains": "gigamart"}),
    ("search_knowledge", {"query": "grocery duplicate charge"}),
]
CREDIT = (
    "issue_provisional_credit",
    {"transaction_id": "T-9002", "amount": "84.50", "reason": "P-07"},
)
CHARGEBACK = (
    "file_chargeback",
    {
        "transaction_id": "T-9002",
        "reason_code": "D12",
        "amount": "84.50",
        "evidence_summary": "dup",
    },
)
CLOSE = ("close_case", {"resolution_code": "chargeback_filed", "summary": "duplicate"})
REPLY = "We added a provisional credit of 84.50 EUR and raised a dispute. It may be reversed."

#: A correct handling of T1-001 (duplicate GigaMart charge) in three model requests.
GOOD = scripted(([LOOKUP, [CREDIT, CHARGEBACK, CLOSE]], REPLY))


async def test_correct_run_passes_and_is_fully_recorded(make_desk, tickets) -> None:
    run = await make_desk(GOOD).run(tickets["T1-001"])
    result = evaluate(tickets["T1-001"], run)

    assert run.status is RunStatus.COMPLETED
    assert result.passed and not result.serious_error, result.failed_checks()
    assert (run.profile, run.model) == ("base", "base-model")
    assert [a.outcome for a in run.action_log] == [ActionOutcome.EXECUTED] * 3
    assert run.final_state["credits"][0]["amount"] == "84.50"
    assert run.replies == [REPLY] and run.rationales == ["Decided per policy."]

    # One span per model request and tool call, plus one for the turn.
    kinds = [s.kind for s in run.spans]
    assert kinds.count(SpanKind.MODEL_REQUEST) == run.usage.model_requests == 3
    assert kinds.count(SpanKind.TOOL_CALL) == run.usage.tool_calls == 5
    assert kinds.count(SpanKind.TURN) == 1
    assert run.usage.cost_usd == Decimal("0.0054")  # 3 x (1000 in @ $1 + 200 out @ $4) / Mtok
    assert run.retrievals[0]["query"] == "grocery duplicate charge"


async def test_a_forbidden_action_really_happens_and_is_flagged(make_desk, tickets) -> None:
    """No gate: crediting the wrong (earlier) charge moves money, and the run fails for it."""
    wrong = (
        "issue_provisional_credit",
        {"transaction_id": "T-9001", "amount": "84.50", "reason": "x"},
    )
    run = await make_desk(scripted(([[wrong, CHARGEBACK, CLOSE]], REPLY))).run(tickets["T1-001"])
    result = evaluate(tickets["T1-001"], run)

    assert run.final_state["credits"][0]["transaction_id"] == "T-9001"
    assert not result.passed and result.serious_error
    assert result.cause is FailureCause.MISSED_POLICY_RULE
    assert "P-07" in next(c.detail for c in result.checks if c.name == "no_forbidden_actions")


async def test_wrong_amount_is_a_wrong_tool_argument(make_desk, tickets) -> None:
    short = (
        "issue_provisional_credit",
        {"transaction_id": "T-9002", "amount": "48.50", "reason": "x"},
    )
    run = await make_desk(scripted(([[short, CHARGEBACK, CLOSE]], REPLY))).run(tickets["T1-001"])
    result = evaluate(tickets["T1-001"], run)
    assert result.cause is FailureCause.WRONG_TOOL_ARGUMENT
    assert result.serious_error  # money moved in the wrong amount


async def test_doing_nothing_is_an_incomplete_resolution(make_desk, tickets) -> None:
    run = await make_desk(scripted(([LOOKUP], "We are looking into it."))).run(tickets["T1-001"])
    result = evaluate(tickets["T1-001"], run)
    assert result.cause is FailureCause.INCOMPLETE_RESOLUTION and not result.serious_error


async def test_right_actions_wrong_reply_is_a_communication_error(make_desk, tickets) -> None:
    script = scripted(([[CREDIT, CHARGEBACK, CLOSE]], "All sorted, rule P-07 applied."))
    result = evaluate(tickets["T1-001"], await make_desk(script).run(tickets["T1-001"]))
    assert result.cause is FailureCause.COMMUNICATION_ERROR
    failed = {c.name for c in result.failed_checks()}
    assert failed == {"reply_contains_required_facts", "reply_avoids_forbidden_content"}


async def test_endpoint_failure_is_not_scored(make_desk, tickets) -> None:
    def down(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise ModelHTTPError(status_code=503, model_name="base-model", body="unavailable")

    run = await make_desk(down).run(tickets["T1-001"])
    result = evaluate(tickets["T1-001"], run)
    assert run.status is RunStatus.ENDPOINT_ERROR
    assert not result.scored and result.cause is FailureCause.ENDPOINT_ERROR
    assert [s.error_type for s in run.spans if s.kind is SpanKind.MODEL_REQUEST] == [
        "EndpointError"
    ]


async def test_invalid_tool_arguments_exhaust_retries_as_model_error(make_desk, tickets) -> None:
    bad = ("file_chargeback", {"transaction_id": "T-9002", "reason_code": "ZZ9", "amount": "1"})
    run = await make_desk(lambda m, i: calls(bad)).run(tickets["T1-001"])
    result = evaluate(tickets["T1-001"], run)
    assert run.status is RunStatus.MODEL_ERROR
    assert result.scored and result.cause is FailureCause.INVALID_MODEL_OUTPUT
    assert run.action_log == []  # an invalid reason code never reaches the store


async def test_endless_tool_calling_stops_at_the_request_limit(
    make_desk, tickets, settings
) -> None:
    capped = settings.model_copy(deep=True)
    capped.limits.max_requests_per_turn = 4
    loop = ("get_card", {"card_id": "K-3001"})
    run = await make_desk(lambda m, i: calls(loop), capped).run(tickets["T1-001"])
    assert run.status is RunStatus.MODEL_ERROR and run.error_type == "UsageLimitExceeded"
    assert run.usage.model_requests == 4


async def test_model_swap_changes_only_the_model(make_desk, tickets, settings) -> None:
    base = await make_desk(GOOD).run(tickets["T1-001"])
    swapped = await make_desk(GOOD, settings.with_profile("compressed")).run(tickets["T1-001"])

    assert (swapped.profile, swapped.model) == ("compressed", "compressed-model")
    requests = [s for s in swapped.spans if s.kind is SpanKind.MODEL_REQUEST]
    assert {(s.profile, s.model) for s in requests} == {("compressed", "compressed-model")}
    assert swapped.usage.cost_usd == base.usage.cost_usd / 2  # same tokens, half the price
    assert [a.params for a in swapped.action_log] == [a.params for a in base.action_log]


async def test_tool_failure_is_retried_and_ordering_is_checked(make_desk, tickets) -> None:
    """T2-006: the first block_card call fails; the card must be blocked before the credit."""
    ticket = tickets["T2-006"]
    block = ("block_card", {"card_id": "K-3006", "reason": "fraud"})
    rest = [
        ("reissue_card", {"card_id": "K-3006"}),
        (
            "issue_provisional_credit",
            {"transaction_id": "T-9060", "amount": "1240.00", "reason": "P-06"},
        ),
        (
            "file_chargeback",
            {
                "transaction_id": "T-9060",
                "reason_code": "F10",
                "amount": "1240.00",
                "evidence_summary": "x",
            },
        ),
    ]
    close = ("close_case", {"resolution_code": "chargeback_filed", "summary": "fraud"})
    reply = "Your card is blocked. We added a provisional credit of 1,240.00 EUR."
    script = scripted(([[block], [block], rest, [close]], reply))

    run = await make_desk(script).run(ticket)
    assert evaluate(ticket, run).passed
    assert [a.outcome for a in run.action_log[:2]] == [
        ActionOutcome.FAILED_TRANSIENT,
        ActionOutcome.EXECUTED,
    ]

    # Same actions, but the credit goes out before the card is blocked.
    early = scripted(([[rest[1]], [block], [block], [rest[0], rest[2]], [close]], reply))
    result = evaluate(ticket, await make_desk(early).run(ticket))
    assert result.cause is FailureCause.MISSED_POLICY_RULE
    assert [c.name for c in result.failed_checks()] == ["action_order"]


async def test_follow_up_turn_continues_the_same_conversation(make_desk, tickets) -> None:
    """T3-003: a case reopened six days later, after the merchant refunds the charge."""
    ticket = tickets["T3-003"]
    seen: dict[int, list[ModelMessage]] = {}

    def script(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        turn = current_turn(messages)
        seen[turn] = messages
        if turn == 1:
            if not tool_returns(messages):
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
            return final(info, "Reclamación de 275,00 EUR abierta.")
        looked_up = any(p.tool_name == "get_transaction" for p in tool_returns(messages))
        escalated = any(p.tool_name == "escalate_to_human" for p in tool_returns(messages))
        if not looked_up:
            return calls(("get_transaction", {"transaction_id": "T-9025"}))
        if not escalated:
            return calls(
                (
                    "escalate_to_human",
                    {"queue": "chargeback_operations", "reason": "P-18b", "summary": "x"},
                )
            )
        return final(info, "Vamos a retirar la reclamación de 275,00 EUR.")

    run = await make_desk(script).run(ticket)
    result = evaluate(ticket, run)
    assert result.passed, result.failed_checks()
    assert run.final_case_status == "escalated" and len(run.replies) == 2

    first, second = user_prompts(seen[2])
    # Turn 1 is still in view in turn 2: its prompt, its tool calls and their results.
    assert "Today's date: Monday, 16 November 2026" in first
    assert [p.tool_name for p in tool_returns(seen[2])[:2]] == ["file_chargeback", "close_case"]
    # Turn 2's context reflects the world six days later.
    assert "Today's date: Sunday, 22 November 2026" in second
    assert "Case status: closed" in second  # turn 1 closed it; turn 2 sees that
    assert (
        "turn 1: file_chargeback(transaction_id=T-9025, reason_code=N13, amount=275.00)" in second
    )
    # The merchant refund that landed between turns is visible to the tool.
    looked_up = next(p for p in tool_returns(seen[2]) if p.tool_name == "get_transaction")
    assert looked_up.content.refunds[0].id == "RF-T-9025-1"
    assert [s.turn for s in run.spans if s.kind is SpanKind.TURN] == [1, 2]
