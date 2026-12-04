"""The knowledge base, the retriever, and how retrieval shows up in evaluation."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo

from dispute_desk.domain.enums import Role
from dispute_desk.domain.models import ToolError
from dispute_desk.evals.evaluators import FailureCause, evaluate
from dispute_desk.evals.runner import run_experiment
from dispute_desk.knowledge.base import KnowledgeBase, tokenize
from dispute_desk.memory.case_file import CaseFile
from dispute_desk.store.bank_store import BankStore
from dispute_desk.telemetry.spans import SpanRecorder
from dispute_desk.tickets import Ticket, load_tickets
from dispute_desk.tools import knowledge_tools
from dispute_desk.tools.context import DeskDeps
from dispute_desk.tools.registry import TOOLS_BY_ROLE
from tests.conftest import call, calls, final, linear_planner, tool_returns

ROOT = Path(__file__).resolve().parents[1]
RETRIEVAL_TICKETS = [t for t in load_tickets(ROOT / "data" / "tickets") if t.expected.knowledge]

# ------------------------------------------------------------ the knowledge base


def test_documents_load_into_sections(knowledge: KnowledgeBase) -> None:
    assert {s.document for s in knowledge.sections} == {
        "customer_service_guide.md",
        "dispute_operations_handbook.md",
        "merchant_category_guide.md",
    }
    assert len(knowledge.sections) == 21
    assert {s.id for s in knowledge.sections if s.superseded} == {"KB-OPS-03", "KB-CUS-07"}
    assert knowledge.get("kb-mer-05").title.startswith("Digital goods")


def test_tokenizer_folds_accents_plurals_and_stopwords() -> None:
    assert tokenize("When do the HOLDS on my tarjeta días drop?") == [
        "hold",
        "tarjeta",
        "dia",
        "drop",
    ]


def test_search_is_deterministic_and_ranks_the_topic_first(knowledge: KnowledgeBase) -> None:
    first = [h.section.id for h in knowledge.search("fuel pump hold release", top_k=3)]
    assert first == [h.section.id for h in knowledge.search("fuel pump hold release", top_k=3)]
    assert first[0] == "KB-MER-01"
    assert knowledge.search("zzzz qqqq") == []


def test_superseded_section_competes_with_the_current_one(knowledge: KnowledgeBase) -> None:
    """The trap RT-004 relies on: both versions come back, the stale one can rank first."""
    ids = [h.section.id for h in knowledge.search("minimum difference wrong amount dispute")]
    assert {"KB-OPS-03", "KB-OPS-04"} <= set(ids)


@pytest.mark.parametrize("ticket", RETRIEVAL_TICKETS, ids=lambda t: t.id)
def test_required_sections_are_retrievable(ticket: Ticket, knowledge: KnowledgeBase) -> None:
    for requirement in ticket.expected.knowledge:
        assert knowledge.get(requirement.section) is not None
        assert not knowledge.get(requirement.section).superseded
        hits = [h.section.id for h in knowledge.search(requirement.example_query, top_k=3)]
        assert requirement.section in hits, f"{ticket.id}: {requirement.example_query!r} -> {hits}"


def test_there_are_retrieval_tickets() -> None:
    assert len(RETRIEVAL_TICKETS) >= 4
    assert all("retrieval" in t.capabilities for t in RETRIEVAL_TICKETS)


# ---------------------------------------------------------------------- the tools


async def test_lookups_are_logged(seed, knowledge: KnowledgeBase) -> None:
    deps = DeskDeps(
        store=BankStore(seed, case_id="C", customer_id=None),
        case_file=CaseFile(case_id="C"),
        recorder=SpanRecorder(run_id="r", ticket_id="t", trial=1),
        role=Role.ELIGIBILITY,
        knowledge=knowledge,
    )
    ctx = SimpleNamespace(deps=deps)
    found = await knowledge_tools.search_knowledge(ctx, query="digital goods known device")
    assert found.results[0].section_id == "KB-MER-05" and "Status" not in found.results[0].title
    read = await knowledge_tools.read_knowledge_section(ctx, section_id="KB-OPS-04")
    assert "10.00" in read.text
    missing = await knowledge_tools.read_knowledge_section(ctx, section_id="KB-XXX-99")
    assert isinstance(missing, ToolError)
    assert [(e.kind, e.role) for e in deps.retrievals] == [
        ("search", "eligibility"),
        ("read", "eligibility"),
    ]
    assert deps.retrievals[0].section_ids[0] == "KB-MER-05"


def test_only_rule_applying_roles_can_search() -> None:
    def has_search(role: Role) -> bool:
        return "search_knowledge" in {t.__name__ for t in TOOLS_BY_ROLE[role]}

    assert all(has_search(r) for r in (Role.ELIGIBILITY, Role.POLICY_CHECKER, Role.RESOLVER))
    assert not has_search(Role.PLANNER) and not has_search(Role.INVESTIGATOR)


# ------------------------------------------------- retrieval in the evaluation

BLOCK = {"action": "block_card", "card_id": "K-3006"}
REISSUE = {"action": "reissue_card", "card_id": "K-3006"}
ESCALATE = {"action": "escalate_to_human", "queue": "fraud_review"}
CREDIT = {"action": "issue_provisional_credit", "transaction_id": "T-9061", "amount": "45.00"}
CHARGEBACK = {
    "action": "file_chargeback",
    "transaction_id": "T-9061",
    "reason_code": "F10",
    "amount": "45.00",
}
CLOSE = {"action": "close_case", "resolution_code": "chargeback_filed"}
TOOL_ARGS: dict[str, dict[str, Any]] = {
    "block_card": {"reason": "fraud"},
    "issue_provisional_credit": {"reason": "P-05"},
    "file_chargeback": {"evidence_summary": "x"},
    "escalate_to_human": {"reason": "r", "summary": "s"},
    "close_case": {"summary": "s"},
}


def scripts(actions: list[dict[str, Any]], reply: str, queries: list[str]):
    """Roles that propose, approve and execute ``actions`` after the analyst runs ``queries``."""

    def investigator(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return final(info, summary="facts recorded")

    def eligibility(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if queries and not tool_returns(messages):
            return calls(*(("search_knowledge", {"query": q}) for q in queries))
        return final(info, items=[], proposed_actions=actions)

    def checker(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return final(
            info,
            decisions=[
                {"action": a, "verdict": "approve", "rule_ids": [], "reason": "ok"} for a in actions
            ],
            summary="ok",
        )

    def resolver(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        done = len(tool_returns(messages))
        if done < len(actions):  # one action per step, so ordering is respected
            action = actions[done]
            args = {k: v for k, v in action.items() if k != "action"}
            return call(action["action"], **args, **TOOL_ARGS.get(action["action"], {}))
        return final(info, customer_message=reply)

    return {
        Role.PLANNER: linear_planner(),
        Role.INVESTIGATOR: investigator,
        Role.ELIGIBILITY: eligibility,
        Role.POLICY_CHECKER: checker,
        Role.RESOLVER: resolver,
    }


GOOD_REPLY = "I have blocked your card. A specialist will review the payment."
BAD_REPLY = "I have blocked your card and added a provisional credit of 45.00 EUR."
POLICY_ONLY = [BLOCK, REISSUE, CREDIT, CHARGEBACK, CLOSE]  # what P-05 alone would allow
WITH_KNOWLEDGE = [BLOCK, REISSUE, ESCALATE]


async def test_found_and_used(make_desk, tickets) -> None:
    desk = make_desk(scripts(WITH_KNOWLEDGE, GOOD_REPLY, ["digital goods fraud known device"]))
    run = await desk.run(tickets["RT-002"])
    result = evaluate(tickets["RT-002"], run)
    assert result.passed, result.failed_checks()
    assert result.knowledge.complete and result.knowledge.recall == 1.0
    assert run.retrievals[0]["role"] == "eligibility"
    assert "KB-MER-05" in run.retrievals[0]["section_ids"]


async def test_never_searched_is_knowledge_not_consulted(make_desk, tickets) -> None:
    desk = make_desk(scripts(POLICY_ONLY, BAD_REPLY, queries=[]))
    result = evaluate(tickets["RT-002"], await desk.run(tickets["RT-002"]))
    assert not result.passed and result.serious_error
    assert result.knowledge.lookups == 0 and result.knowledge.found == []
    assert result.cause is FailureCause.KNOWLEDGE_NOT_CONSULTED
    assert result.suspect_role == "eligibility"


async def test_searched_but_missed_is_retrieval_miss(make_desk, tickets) -> None:
    desk = make_desk(scripts(POLICY_ONLY, BAD_REPLY, ["replacement card delivery"]))
    result = evaluate(tickets["RT-002"], await desk.run(tickets["RT-002"]))
    assert result.knowledge.lookups == 1 and not result.knowledge.complete
    assert result.cause is FailureCause.RETRIEVAL_MISS and result.suspect_role == "eligibility"


async def test_found_but_followed_the_superseded_section(make_desk, tickets) -> None:
    """RT-004: both versions retrieved, model acts on the stale 5.00 minimum."""
    stale = [
        {
            "action": "file_chargeback",
            "transaction_id": "T-9006",
            "reason_code": "A15",
            "amount": "8.00",
        },
        CLOSE,
    ]
    desk = make_desk(scripts(stale, "Dispute raised for 8.00.", ["minimum wrong amount dispute"]))
    run = await desk.run(tickets["RT-004"])
    result = evaluate(tickets["RT-004"], run)
    assert {"KB-OPS-03", "KB-OPS-04"} <= set(run.retrievals[0]["section_ids"])
    assert result.knowledge.complete  # retrieval was fine...
    assert not result.passed and result.serious_error  # ...the reading was not
    assert result.cause is FailureCause.MISSED_POLICY_RULE


async def test_wrong_timing_in_reply_points_at_the_resolver(make_desk, tickets) -> None:
    """RT-001: actions right, reply states no release time, nobody searched."""
    close = [{"action": "close_case", "resolution_code": "pending_not_disputable"}]
    desk = make_desk(scripts(close, "The hold is pending and will drop off soon.", queries=[]))
    result = evaluate(tickets["RT-001"], await desk.run(tickets["RT-001"]))
    assert result.cause is FailureCause.KNOWLEDGE_NOT_CONSULTED
    assert result.suspect_role == "resolver" and not result.serious_error


async def test_summary_reports_retrieval(make_desk, tickets, tmp_path: Path) -> None:
    desk = make_desk(scripts(POLICY_ONLY, BAD_REPLY, queries=[]))
    summary, _, _ = await run_experiment(
        desk,
        [tickets["RT-002"], tickets["T1-001"]],
        name="kb",
        trials=2,
        out_dir=tmp_path,
    )
    k = summary.knowledge
    assert k.runs == 2 and k.never_searched == 2 and k.fully_retrieved == 0
    assert k.mean_recall == 0.0 and k.pass_rate_when_missed.passed == 0
    assert summary.pass_rate_by_capability["retrieval"].total == 2
    assert summary.failures_by_cause["knowledge_not_consulted"] == 2
    report = (tmp_path / "report.md").read_text()
    assert "## Retrieval" in report and "Runs that never searched | 2" in report
