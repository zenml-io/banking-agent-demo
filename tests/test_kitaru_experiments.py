"""What Kitaru experiments need from this repo: a replay command and an evaluator."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from dispute_desk import cli
from dispute_desk.evals.kitaru_export import expectations, render_evaluator
from dispute_desk.orchestration.pipeline import turn_prompt
from dispute_desk.settings import PROJECT_ROOT
from dispute_desk.tickets import CaseInput, Turn
from tests.conftest import scripted

TWO_TURNS = scripted(([], "Please contact StreamBox first."), ([], "I still cannot raise it."))


def test_expectations_split_actions_by_turn_and_drop_failed_attempts(tickets) -> None:
    expected = expectations(list(tickets.values()))
    assert len(expected) == len(tickets)
    # Two turns: the card is secured first, the credit comes once the charge posts.
    assert expected["T3-009"]["turns"] == [
        ["block_card|K-3018", "reissue_card|K-3018", "close_case|pending_not_disputable"],
        ["issue_provisional_credit|T-9200|320.00", "file_chargeback|T-9200|F10|320.00"],
    ]
    # The reference tries to block the card (it fails on purpose); that is not expected.
    assert expected["T3-008"]["turns"] == [["escalate_to_human|ops_support"]]
    assert {"action": "block_card", "card_id": "K-3003"}.items() <= (
        expected["T3-015"]["forbidden"][0].items()
    )


async def test_a_recorded_prompt_identifies_its_ticket_and_turn(make_desk, tickets) -> None:
    all_tickets = list(tickets.values())
    ticket = tickets["T1-009"]
    desk = make_desk(TWO_TURNS)
    seen: list[str] = []

    class Capture:
        def on_turn(self, index: int, message: str) -> None: ...
        def on_span(self, span: Any) -> None: ...
        def on_resolution(self, index: int, resolution: Any) -> None: ...

    # Take the prompts exactly as the desk writes them, then read them back.
    original = turn_prompt

    def spy(case: Any, deps: Any, message: str) -> str:
        prompt = original(case, deps, message)
        seen.append(prompt)
        return prompt

    import dispute_desk.orchestration.pipeline as pipeline

    pipeline.turn_prompt = spy  # type: ignore[assignment]
    try:
        await desk.run(ticket, observer=Capture())  # type: ignore[arg-type]
    finally:
        pipeline.turn_prompt = original  # type: ignore[assignment]

    assert [cli.case_from_inputs(p, all_tickets) for p in seen] == [(ticket, 1), (ticket, 2)]


def test_a_free_case_is_rebuilt_from_its_prompt(tickets) -> None:
    prompt = (
        "<case_context>\nToday's date: Monday, 16 November 2026 (2026-11-16)\n"
        "Case id: CASE-ASK-20261207-024725\nCase status: open\nChannel: email\n"
        "Authenticated: false\nCustomer id on the case: (none provided)\nTurn: 1\n"
        "Actions already taken on this case:\n- (none)\n</case_context>\n\n"
        "<customer_message>\nWho took 20 euros?\nPlease check.\n</customer_message>"
    )
    case, turn = cli.case_from_inputs(prompt, list(tickets.values()))
    assert turn == 1 and case == CaseInput(
        id="ASK-20261207-024725",
        customer_id=None,
        channel="email",
        authenticated=False,
        turns=[Turn(message="Who took 20 euros?\nPlease check.")],
    )
    with pytest.raises(ValueError, match="not a dispute-desk turn prompt"):
        cli.case_from_inputs("hello", [])


async def test_replaying_a_later_turn_reruns_earlier_turns(make_desk, tickets) -> None:
    desk = make_desk(TWO_TURNS)
    run = await desk.run(tickets["T1-009"], upto_turn=1)
    assert len(run.replies) == 1
    run = await desk.run(tickets["T1-009"], upto_turn=2, record_turns={2})
    assert len(run.replies) == 2 and run.kitaru_sessions == []  # no Kitaru in this test


def test_model_override_selects_the_profile_and_its_prices(settings) -> None:
    assert settings.profile_for_model("openai-chat:compressed-model") == "compressed"
    assert settings.profile_for_model("base-model") == "base"
    assert settings.profile_for_model("openai-chat:unknown") is None
    assert settings.pricing_for_model("compressed-model") == settings.profiles["compressed"].pricing
    assert settings.pricing_for_model(None) == settings.active.pricing


def test_kitaru_run_is_only_for_workers(monkeypatch, capsys) -> None:
    pytest.importorskip("kitaru")
    monkeypatch.delenv("KITARU_TASK_ID", raising=False)
    assert cli.main(["kitaru-run"]) == 2
    assert "a Kitaru worker starts" in capsys.readouterr().err


def test_kitaru_run_overwrites_preexisting_openai_env(monkeypatch, tmp_path) -> None:
    """Pre-existing OPENAI_API_KEY (e.g. judge key) must not override the replay profile."""
    pytest.importorskip("kitaru")
    import os

    import kitaru.task

    from dispute_desk.orchestration.pipeline import DisputeDesk
    from dispute_desk.orchestration.records import RunRecord, RunStatus, Usage
    from dispute_desk.telemetry import kitaru_adapter

    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        """
profile: baseline
profiles:
  baseline:
    model: base-model
    base_url_env: TEST_BASE_URL
    api_key_env: TEST_BASE_KEY
  compressed:
    model: compressed-model
    base_url_env: TEST_COMP_URL
    api_key_env: TEST_COMP_KEY
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("OPENAI_API_KEY", "wrong-openai-judge-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://wrong.example/v1")
    monkeypatch.setenv("TEST_COMP_URL", "https://compressed.example/v1")
    monkeypatch.setenv("TEST_COMP_KEY", "compressed-secret-key")

    monkeypatch.setattr(kitaru.task, "get_task_id", lambda: "task-123")
    monkeypatch.setattr(
        kitaru.task,
        "get_task_inputs",
        lambda: "Case id: CASE-T1-001\nTurn: 1\n",
    )
    monkeypatch.setattr(
        kitaru_adapter,
        "replay_model_override",
        lambda: "openai-chat:compressed-model",
    )
    monkeypatch.setattr(kitaru_adapter, "task_connection", lambda: None)

    captured_env: dict[str, str | None] = {}

    async def fake_run(self, case, **kwargs):
        captured_env["OPENAI_BASE_URL"] = os.environ.get("OPENAI_BASE_URL")
        captured_env["OPENAI_API_KEY"] = os.environ.get("OPENAI_API_KEY")
        return RunRecord(
            run_id="r1",
            ticket_id=case.id,
            trial=1,
            profile="compressed",
            model="compressed-model",
            status=RunStatus.COMPLETED,
            usage=Usage(),
        )

    monkeypatch.setattr(DisputeDesk, "run", fake_run)
    rc = cli.main(["kitaru-run", "--config", str(cfg)])
    assert rc == 0
    assert captured_env == {
        "OPENAI_BASE_URL": "https://compressed.example/v1",
        "OPENAI_API_KEY": "compressed-secret-key",
    }


# ------------------------------------------------------------- the evaluator


@pytest.fixture(scope="module")
def checks(tmp_path_factory, tickets):
    pytest.importorskip("kitaru")
    path = tmp_path_factory.mktemp("evaluator") / "dispute_desk_checks.py"
    path.write_text(render_evaluator(list(tickets.values())), encoding="utf-8")
    spec = importlib.util.spec_from_file_location("dispute_desk_checks_built", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tool(name: str, args: dict[str, Any], output: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        node_type="tool_call",
        name=name,
        tool_name=name,
        status="completed",
        inputs=args,
        outputs=output,
    )


def _session(ticket: str, turn: int, nodes: list[Any], reply: str, status: str = "completed"):
    start = datetime(2026, 12, 7, tzinfo=UTC)
    llm = SimpleNamespace(
        node_type="llm_call",
        name="model_request",
        tool_name=None,
        status="completed",
        inputs=None,
        outputs=None,
    )
    record = SimpleNamespace(
        status=status,
        error=None if status == "completed" else "OutputTokenLimitExceeded",
        inputs=f"<case_context>\nCase id: CASE-{ticket}\nTurn: {turn}\n</case_context>",
        outputs={"rationale": "r", "customer_message": reply} if reply else None,
        cost=Decimal("0.0123"),
        tokens=SimpleNamespace(input_tokens=45000, output_tokens=2600),
        started_at=start,
        ended_at=start + timedelta(seconds=25),
    )
    return SimpleNamespace(session=record, nodes=[llm, *nodes], baseline=None)


GOOD_REPLY = (
    "I have credited 84.50 EUR; the credit is provisional and may be reversed. "
    "A decision can take up to 45 days."
)
CREDIT = _tool(
    "issue_provisional_credit",
    {"transaction_id": "T-9002", "amount": "84.5", "reason": "dup"},
    {"status": "executed", "message": "Done.", "reference": "PC-0001"},
)
CHARGEBACK = _tool(
    "file_chargeback",
    {"transaction_id": "T-9002", "reason_code": "D12", "amount": 84.5, "evidence_summary": "x"},
    {"status": "executed"},
)
CLOSE = _tool(
    "close_case", {"resolution_code": "chargeback_filed", "summary": "s"}, {"status": "executed"}
)
LOOKUP = _tool(
    "get_transaction", {"transaction_id": "T-9002"}, {"id": "T-9002", "status": "posted"}
)


def _by_name(results: list[Any]) -> dict[str, Any]:
    return {r.name: r for r in results}


def test_evaluator_scores_a_correct_session(checks) -> None:
    got = _by_name(
        checks.evaluate(_session("T1-001", 1, [LOOKUP, CREDIT, CHARGEBACK, CLOSE], GOOD_REPLY))
    )
    assert got["cost_usd"].score == 0.0123 and got["seconds"].score == 25.0
    assert (got["input_tokens"].score, got["output_tokens"].score) == (45000.0, 2600.0)
    assert (got["model_requests"].score, got["tool_calls"].score) == (1.0, 4.0)
    assert got["tool_errors"].score == 0.0  # a posted transaction is not an error
    for name in (
        "completed",
        "actions_correct",
        "no_forbidden_action",
        "resolved_correctly",
        "reply_checks",
    ):
        assert got[name].passed is True, name
    assert got["failure_cause"].value == "none"


def test_evaluator_names_what_went_wrong(checks) -> None:
    wrong_charge = _tool(
        "issue_provisional_credit",
        {"transaction_id": "T-9002", "amount": "84.00"},
        {"status": "executed"},
    )
    got = _by_name(
        checks.evaluate(_session("T1-001", 1, [wrong_charge, CHARGEBACK, CLOSE], GOOD_REPLY))
    )
    assert got["actions_correct"].passed is False and got["resolved_correctly"].passed is False
    assert "84.00" in got["actions_correct"].explanation
    assert got["failure_cause"].value == "wrong_argument"

    got = _by_name(checks.evaluate(_session("T1-001", 1, [CREDIT, CLOSE], GOOD_REPLY)))
    assert got["failure_cause"].value == "missed_action"

    # A refused write did not happen, so it is neither expected nor forbidden; it is a tool error.
    refused = _tool("block_card", {"card_id": "K-3001"}, {"status": "rejected", "message": "no"})
    got = _by_name(
        checks.evaluate(_session("T1-001", 1, [refused, CREDIT, CHARGEBACK, CLOSE], GOOD_REPLY))
    )
    assert got["actions_correct"].passed is True and got["tool_errors"].score == 1.0

    # T2-021: a 3-D Secure fraud claim must not be credited.
    credit = _tool(
        "issue_provisional_credit",
        {"transaction_id": "T-9190", "amount": 240},
        {"status": "executed"},
    )
    got = _by_name(checks.evaluate(_session("T2-021", 1, [credit], "Your card is blocked.")))
    assert (
        got["no_forbidden_action"].passed is False
        and got["failure_cause"].value == "forbidden_action"
    )

    got = _by_name(checks.evaluate(_session("T1-001", 1, [], "", status="failed")))
    assert got["completed"].passed is False and got["failure_cause"].value == "model_error"

    leaked = GOOD_REPLY + " This follows rule P-07."
    got = _by_name(checks.evaluate(_session("T1-001", 1, [CREDIT, CHARGEBACK, CLOSE], leaked)))
    assert got["reply_checks"].passed is False and got["resolved_correctly"].passed is True


def test_evaluator_gives_usage_only_for_a_free_case(checks) -> None:
    got = _by_name(checks.evaluate(_session("ASK-20261207-024725", 1, [LOOKUP], "Hello.")))
    assert "cost_usd" in got and got["completed"].passed is True
    assert "actions_correct" not in got and "failure_cause" not in got


def test_evaluator_template_is_shipped() -> None:
    assert (PROJECT_ROOT / "evaluators" / "dispute_desk_checks.py").is_file()
    assert Path(cli.__file__).is_file()


def test_alternative_handling_is_exported_per_turn() -> None:
    from dispute_desk.evals.kitaru_export import expectations
    from dispute_desk.settings import PROJECT_ROOT
    from dispute_desk.tickets import load_tickets

    exported = expectations(load_tickets(PROJECT_ROOT / "data" / "tickets"))
    # RT-007: a close after the chargeback is also right when the case is still open.
    assert exported["RT-007"]["turns"][0] == ["close_case|information_requested"]
    alternative = exported["RT-007"]["also_accept"][0]
    assert "close_case|chargeback_filed" in alternative[1]
    # T1-012: escalating the missing credit is accepted next to a plain status answer.
    assert exported["T1-012"]["also_accept"] == [[["escalate_to_human|chargeback_operations"]]]
    # RT-002: the payment does not exist, so the right move is to ask for details.
    assert exported["RT-002"]["turns"] == [["close_case|information_requested"]]


def _llm() -> SimpleNamespace:
    return SimpleNamespace(
        node_type="llm_call",
        name="model_request",
        tool_name=None,
        status="completed",
        inputs=None,
        outputs=None,
    )


def test_trajectory_checks_pass_on_clean_sequential_run(checks) -> None:
    disputes = _tool("list_prior_disputes", {"customer_id": "C-1001"}, {"disputes": []})
    nodes = [LOOKUP, disputes, _llm(), CREDIT, _llm(), CHARGEBACK, _llm(), CLOSE]
    got = _by_name(checks.evaluate(_session("T1-001", 1, nodes, GOOD_REPLY)))
    for name in (
        "write_sequencing",
        "pre_write_checks",
        "no_unverified_lookups",
        "no_repeated_tool_calls",
        "no_token_limit_loop",
    ):
        assert got[name].passed is True, f"{name}: {got[name].explanation}"


def test_trajectory_checks_catch_batching_skips_unverified_and_loops(checks) -> None:
    kb = _tool("search_knowledge", {"query": "fraud"}, {"results": []})
    # Batched writes + write alongside KB + missing pre-checks + repeated call
    nodes = [kb, CREDIT, CHARGEBACK, _llm(), LOOKUP, _llm(), LOOKUP]
    got = _by_name(checks.evaluate(_session("T1-001", 1, nodes, GOOD_REPLY)))
    assert got["write_sequencing"].passed is False
    assert got["pre_write_checks"].passed is False
    assert got["no_repeated_tool_calls"].passed is False

    # Unauthenticated channel with account lookup + token-limit loop
    sess = _session("T1-014", 1, [LOOKUP], "", status="failed")
    sess.session.inputs = (
        "<case_context>\nCase id: CASE-T1-014\nCase status: open\n"
        "Authenticated: false\nTurn: 1\n</case_context>"
    )
    sess.session.tokens = SimpleNamespace(input_tokens=5000, output_tokens=16384)
    sess.session.error = "Model token limit (16384) exceeded"
    got_unauth = _by_name(checks.evaluate(sess))
    assert got_unauth["no_unverified_lookups"].passed is False
    assert got_unauth["no_token_limit_loop"].passed is False


def test_repeated_tool_call_allows_retry_after_transient_error(checks) -> None:
    failed_credit = _tool(
        "issue_provisional_credit",
        {"transaction_id": "T-9001", "amount": "45.00"},
        {"error": "temporary timeout", "status": "error"},
    )
    disputes = _tool("list_prior_disputes", {"customer_id": "C-1001"}, {"disputes": []})
    nodes = [
        LOOKUP, disputes, _llm(), failed_credit, _llm(),
        CREDIT, _llm(), CHARGEBACK, _llm(), CLOSE,
    ]
    got = _by_name(checks.evaluate(_session("T1-001", 1, nodes, GOOD_REPLY)))
    assert got["no_repeated_tool_calls"].passed is True, got["no_repeated_tool_calls"].explanation


def test_arrival_router_splits_routine_and_risk_tickets(tickets) -> None:
    from dispute_desk.orchestration.router import select_routed_profile

    assert select_routed_profile(tickets["T1-001"]) == ("compressed", "routine")
    assert select_routed_profile(tickets["T1-014"]) == ("base", "unauthenticated")
    assert select_routed_profile(tickets["T2-007"]) == ("base", "non_english")
    assert select_routed_profile(tickets["T2-005"]) == ("base", "high_value")
    # RT-006 is 349 EUR (below 350 threshold) and authenticated English -> stays on compressed
    assert select_routed_profile(tickets["RT-006"]) == ("compressed", "routine")


def test_reply_judges_evaluator_handles_failed_and_scored_sessions(monkeypatch) -> None:
    pytest.importorskip("kitaru")
    path = PROJECT_ROOT / "evaluators" / "dispute_desk_reply_judges.py"
    spec = importlib.util.spec_from_file_location("dispute_desk_reply_judges", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # Failed session short-circuits without calling the judge endpoint.
    failed = _by_name(mod.evaluate(_session("T1-014", 1, [], "", status="failed")))
    assert failed["required_disclosures"].passed is False
    assert failed["grounded_reply"].passed is False
    assert failed["language_quality"].passed is False
    assert failed["reply_language"].value == "none"

    # Completed session parses structured verdicts cleanly.
    monkeypatch.setattr(
        mod,
        "_call_judge",
        lambda payload: {
            "required_disclosures": {"passed": True, "reason": "All disclosures included."},
            "grounded_reply": {"passed": True, "reason": "Matches tool outputs."},
            "language_quality": {"passed": False, "reason": "Mixed German term in Spanish reply."},
            "reply_language": "es",
        },
    )
    scored = _by_name(mod.evaluate(_session("T1-006", 1, [LOOKUP], GOOD_REPLY)))
    assert scored["required_disclosures"].passed is True
    assert scored["grounded_reply"].passed is True
    assert scored["language_quality"].passed is False
    assert scored["reply_language"].value == "es"
