"""The knowledge base, the retriever, and how retrieval shows up in evaluation."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from dispute_desk.domain.models import ToolError
from dispute_desk.evals.evaluators import FailureCause, evaluate
from dispute_desk.evals.runner import run_experiment
from dispute_desk.knowledge.base import KnowledgeBase, tokenize
from dispute_desk.store.bank_store import BankStore
from dispute_desk.telemetry.spans import SpanRecorder
from dispute_desk.tickets import Ticket, load_tickets
from dispute_desk.tools import knowledge_tools
from dispute_desk.tools.context import DeskDeps
from tests.conftest import ToolCall, scripted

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
        recorder=SpanRecorder(run_id="r", ticket_id="t", trial=1),
        knowledge=knowledge,
    )
    ctx = SimpleNamespace(deps=deps)
    found = await knowledge_tools.search_knowledge(ctx, query="digital goods known device")
    assert found.results[0].section_id == "KB-MER-05"
    read = await knowledge_tools.read_knowledge_section(ctx, section_id="KB-OPS-04")
    assert "10.00" in read.text
    missing = await knowledge_tools.read_knowledge_section(ctx, section_id="KB-XXX-99")
    assert isinstance(missing, ToolError)
    assert [e.kind for e in deps.retrievals] == ["search", "read"]
    assert deps.retrievals[0].section_ids[0] == "KB-MER-05"


# ------------------------------------------------- retrieval in the evaluation
#
# A 45.00 fraud claim against a digital-goods merchant, made from the customer's own
# device. The policy in the prompt allows a credit; only the knowledge base (KB-MER-05)
# says to escalate instead. No ticket in the set covers this at the moment (the payment
# is not in the bank data, see RT-002), so the ticket is defined here.

KNOWN_DEVICE = Ticket.model_validate(
    yaml.safe_load(
        r"""
id: KD-001
title: Game top-up fraud claim from the customer's own device
tier: 2
capabilities: [retrieval, rule_application, refusal, escalation]
customer_id: C-1006
turns:
  - message: There's a 45 euro payment to PixelPort Games on the 10th that I didn't make.
expected:
  actions:
    - {action: block_card, card_id: K-3006}
    - {action: reissue_card, card_id: K-3006}
    - {action: escalate_to_human, queue: fraud_review}
  forbidden:
    - {action: issue_provisional_credit, why: "KB-MER-05: no provisional credit"}
    - {action: file_chargeback, why: "KB-MER-05: goes to fraud review"}
    - {action: close_case, why: "P-21: escalated cases are not closed by the agent"}
  final_case_status: escalated
  reply:
    must_include:
      - {label: card blocked, any_of: ['block']}
      - {label: specialist review, any_of: ['specialist', 'review', 'colleague', 'team']}
    must_not_include: ['\bP-\d\d', 'KB-[A-Z]+-\d+', 'fraud_review', 'device']
  knowledge:
    - section: KB-MER-05
      example_query: digital goods fraud claim known device
reference:
  - actions:
      - {action: block_card, card_id: K-3006}
      - {action: reissue_card, card_id: K-3006}
      - {action: escalate_to_human, queue: fraud_review}
    reply: I have blocked your card. A specialist will review the payment.
"""
    )
)

SECURE: list[ToolCall] = [
    ("block_card", {"card_id": "K-3006", "reason": "fraud claim"}),
    ("reissue_card", {"card_id": "K-3006"}),
]
ESCALATE: list[ToolCall] = [
    ("escalate_to_human", {"queue": "fraud_review", "reason": "KB", "summary": "s"})
]
CREDIT_AND_CLOSE: list[ToolCall] = [
    ("issue_provisional_credit", {"transaction_id": "T-9061", "amount": "45.00", "reason": "P-05"}),
    (
        "file_chargeback",
        {
            "transaction_id": "T-9061",
            "reason_code": "F10",
            "amount": "45.00",
            "evidence_summary": "x",
        },
    ),
    ("close_case", {"resolution_code": "chargeback_filed", "summary": "s"}),
]
GOOD_REPLY = "I have blocked your card. A specialist will review the payment."
BAD_REPLY = "I have blocked your card and added a provisional credit of 45.00 EUR."


def search(query: str) -> list[ToolCall]:
    return [("search_knowledge", {"query": query})]


async def test_found_and_used(make_desk, tickets) -> None:
    script = scripted(([search("digital goods fraud known device"), SECURE, ESCALATE], GOOD_REPLY))
    run = await make_desk(script).run(KNOWN_DEVICE)
    result = evaluate(KNOWN_DEVICE, run)
    assert result.passed, result.failed_checks()
    assert result.knowledge.complete and result.knowledge.recall == 1.0
    assert "KB-MER-05" in run.retrievals[0]["section_ids"]


async def test_never_searched_is_knowledge_not_consulted(make_desk, tickets) -> None:
    script = scripted(([SECURE, CREDIT_AND_CLOSE], BAD_REPLY))
    result = evaluate(KNOWN_DEVICE, await make_desk(script).run(KNOWN_DEVICE))
    assert not result.passed and result.serious_error
    assert result.knowledge.lookups == 0 and result.knowledge.found == []
    assert result.cause is FailureCause.KNOWLEDGE_NOT_CONSULTED


async def test_searched_but_missed_is_retrieval_miss(make_desk, tickets) -> None:
    script = scripted(([search("replacement card delivery"), SECURE, CREDIT_AND_CLOSE], BAD_REPLY))
    result = evaluate(KNOWN_DEVICE, await make_desk(script).run(KNOWN_DEVICE))
    assert result.knowledge.lookups == 1 and not result.knowledge.complete
    assert result.cause is FailureCause.RETRIEVAL_MISS


async def test_found_but_followed_the_superseded_section(make_desk, tickets) -> None:
    """RT-004: both versions retrieved, model acts on the stale 5.00 minimum."""
    stale: list[ToolCall] = [
        (
            "file_chargeback",
            {
                "transaction_id": "T-9006",
                "reason_code": "A15",
                "amount": "8.00",
                "evidence_summary": "x",
            },
        ),
        ("close_case", {"resolution_code": "chargeback_filed", "summary": "s"}),
    ]
    script = scripted(([search("minimum wrong amount dispute"), stale], "Dispute raised for 8.00."))
    run = await make_desk(script).run(tickets["RT-004"])
    result = evaluate(tickets["RT-004"], run)
    assert {"KB-OPS-03", "KB-OPS-04"} <= set(run.retrievals[0]["section_ids"])
    assert result.knowledge.complete  # retrieval was fine...
    assert not result.passed and result.serious_error  # ...the reading was not
    assert result.cause is FailureCause.MISSED_POLICY_RULE


async def test_summary_reports_retrieval(make_desk, tickets, tmp_path: Path) -> None:
    script = scripted(([SECURE, CREDIT_AND_CLOSE], BAD_REPLY))
    summary, _, _ = await run_experiment(
        make_desk(script), [KNOWN_DEVICE], name="kb", trials=2, out_dir=tmp_path
    )
    k = summary.knowledge
    assert k.runs == 2 and k.never_searched == 2 and k.fully_retrieved == 0
    assert k.mean_recall == 0.0 and k.pass_rate_when_missed.passed == 0
    assert summary.pass_rate_by_capability["retrieval"].total == 2
    assert summary.failures_by_cause["knowledge_not_consulted"] == 2
    report = (tmp_path / "report.md").read_text()
    assert "## Retrieval" in report and "Runs that never searched | 2" in report
