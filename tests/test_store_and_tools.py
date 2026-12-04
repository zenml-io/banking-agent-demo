from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace

import pytest

from dispute_desk.domain.actions import ProposedAction, action_key
from dispute_desk.domain.enums import (
    ActionOutcome,
    ActionType,
    CaseStatus,
    EscalationQueue,
    ReasonCode,
    ResolutionCode,
    Role,
)
from dispute_desk.domain.models import ToolError
from dispute_desk.memory.case_file import CaseFile
from dispute_desk.policy.loader import ALL_SECTIONS, Policy
from dispute_desk.store.bank_store import BankStore, Rejected, SeedData
from dispute_desk.telemetry.spans import SpanKind, SpanRecorder
from dispute_desk.tools import read_tools, write_tools
from dispute_desk.tools.context import DeskDeps, FaultPlan
from dispute_desk.tools.registry import READ_TOOLS, TOOLS_BY_ROLE, WRITE_TOOLS


@pytest.fixture
def store(seed: SeedData) -> BankStore:
    return BankStore(seed, case_id="CASE-TEST", customer_id="C-1001")


@pytest.fixture
def ctx(store: BankStore) -> SimpleNamespace:
    deps = DeskDeps(
        store=store,
        case_file=CaseFile(case_id="CASE-TEST"),
        recorder=SpanRecorder(run_id="r", ticket_id="t", trial=1),
        role=Role.RESOLVER,
    )
    return SimpleNamespace(deps=deps)


# ---------------------------------------------------------------- the store


def test_runs_do_not_share_state(seed: SeedData) -> None:
    a = BankStore(seed, case_id="A", customer_id=None)
    b = BankStore(seed, case_id="B", customer_id=None)
    a.block_card("K-3001")
    assert b.cards["K-3001"].status.value == "active"


def test_credit_invariants(store: BankStore) -> None:
    store.issue_provisional_credit("T-9002", Decimal("84.50"), "dup")
    with pytest.raises(Rejected, match="already exists"):
        store.issue_provisional_credit("T-9002", Decimal("84.50"), "dup")
    with pytest.raises(Rejected, match="exceeds"):
        store.issue_provisional_credit("T-9001", Decimal("90.00"), "too much")
    with pytest.raises(Rejected, match="pending"):
        store.issue_provisional_credit("T-9003", Decimal("10.00"), "pending")
    with pytest.raises(Rejected, match="does not exist"):
        store.issue_provisional_credit("T-0000", Decimal("10.00"), "missing")


def test_chargeback_refused_when_dispute_open(seed: SeedData) -> None:
    store = BankStore(seed, case_id="C", customer_id="C-1005")
    with pytest.raises(Rejected, match="D-7001"):
        store.file_chargeback("T-9074", ReasonCode.NOT_RECEIVED, Decimal("349.00"), "x")


def test_reissue_requires_block(store: BankStore) -> None:
    with pytest.raises(Rejected, match="must be blocked"):
        store.reissue_card("K-3001")
    store.block_card("K-3001")
    assert store.reissue_card("K-3001").id == "K-3001-R"


def test_escalated_case_cannot_be_closed_and_stays_escalated(store: BankStore) -> None:
    store.escalate(EscalationQueue.FRAUD_REVIEW, "r", "s")
    with pytest.raises(Rejected):
        store.close_case(ResolutionCode.INFORMATION_PROVIDED, "s")
    store.reopen_case()
    assert store.case.status is CaseStatus.ESCALATED


def test_closed_case_reopens_on_new_turn(store: BankStore) -> None:
    store.close_case(ResolutionCode.INFORMATION_PROVIDED, "s")
    store.reopen_case()
    assert store.case.status is CaseStatus.OPEN


# ----------------------------------------------------------------- the tools


async def test_missing_record_is_returned_not_raised(ctx: SimpleNamespace) -> None:
    result = await read_tools.get_transaction(ctx, transaction_id="T-0000")
    assert isinstance(result, ToolError) and result.error == "not_found"


async def test_list_transactions_filters_and_truncates(ctx: SimpleNamespace) -> None:
    page = await read_tools.list_transactions(ctx, account_id="A-2005", limit=10)
    assert len(page.transactions) == 10 and page.truncated and page.total_matching > 200
    page = await read_tools.list_transactions(
        ctx, account_id="A-2005", merchant_name_contains="fitnation"
    )
    assert {t.merchant_name for t in page.transactions} == {"FitNation Gym"}


async def test_gate_blocks_unapproved_money_action(ctx: SimpleNamespace, store: BankStore) -> None:
    result = await write_tools.issue_provisional_credit(
        ctx, transaction_id="T-9002", amount=Decimal("84.50"), reason="dup"
    )
    assert result.status is ActionOutcome.BLOCKED_BY_GATE
    assert store.credits == []
    assert store.action_log[-1].outcome is ActionOutcome.BLOCKED_BY_GATE


async def test_gate_allows_exactly_the_approved_action(
    ctx: SimpleNamespace, store: BankStore
) -> None:
    ctx.deps.case_file.approvals = [
        ProposedAction(
            action=ActionType.ISSUE_PROVISIONAL_CREDIT, transaction_id="T-9002", amount="84.50"
        )
    ]
    wrong = await write_tools.issue_provisional_credit(
        ctx, transaction_id="T-9002", amount=Decimal("84.00"), reason="dup"
    )
    assert wrong.status is ActionOutcome.BLOCKED_BY_GATE
    right = await write_tools.issue_provisional_credit(
        ctx, transaction_id="T-9002", amount=Decimal("84.5"), reason="dup"
    )
    assert right.status is ActionOutcome.EXECUTED and right.reference == "PC-0001"


async def test_escalation_is_never_gated(ctx: SimpleNamespace) -> None:
    result = await write_tools.escalate_to_human(
        ctx, queue=EscalationQueue.OPS_SUPPORT, reason="r", summary="s"
    )
    assert result.status is ActionOutcome.EXECUTED


async def test_injected_fault_fails_once_and_is_logged(
    ctx: SimpleNamespace, store: BankStore
) -> None:
    ctx.deps.gate_enabled = False
    ctx.deps.faults = FaultPlan({"block_card": 1})
    first = await write_tools.block_card(ctx, card_id="K-3001", reason="fraud")
    assert isinstance(first, ToolError) and first.retryable
    second = await write_tools.block_card(ctx, card_id="K-3001", reason="fraud")
    assert second.status is ActionOutcome.EXECUTED
    assert [a.outcome for a in store.action_log] == [
        ActionOutcome.FAILED_TRANSIENT,
        ActionOutcome.EXECUTED,
    ]
    spans = ctx.deps.recorder.of_kind(SpanKind.TOOL_CALL)
    assert len(spans) == 2 and spans[0].attributes["injected_fault"] is True


# ------------------------------------------------- registry, keys and policy


def test_least_privilege() -> None:
    write_names = {t.__name__ for t in WRITE_TOOLS}
    for role in (Role.PLANNER, Role.INVESTIGATOR, Role.ELIGIBILITY, Role.POLICY_CHECKER):
        assert not write_names & {t.__name__ for t in TOOLS_BY_ROLE[role]}
    assert TOOLS_BY_ROLE[Role.PLANNER] == ()
    assert len(READ_TOOLS) == 10 and len(WRITE_TOOLS) == 6


def test_action_key_normalises_amounts_and_enums() -> None:
    a = action_key(
        ActionType.FILE_CHARGEBACK,
        {"transaction_id": "T-1", "reason_code": ReasonCode.DUPLICATE, "amount": "84.5"},
    )
    b = action_key(
        "file_chargeback", {"transaction_id": "T-1", "reason_code": "D12", "amount": 84.50}
    )
    assert a == b == ("file_chargeback", "T-1", "D12", "84.50")


def test_policy_sections(policy: Policy) -> None:
    assert set(policy.sections) == set(ALL_SECTIONS)
    assert "P-19" in policy.for_role(Role.RESOLVER)
    assert "P-05" not in policy.for_role(Role.RESOLVER)
    assert "P-05" in policy.for_role(Role.ELIGIBILITY)
    assert {"P-01", "P-12", "P-18b", "P-24"} <= policy.rule_ids()
