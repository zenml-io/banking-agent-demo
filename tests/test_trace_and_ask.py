"""The terminal trace and the ad-hoc ``ask`` command."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from dispute_desk import cli
from dispute_desk.domain.enums import Role
from dispute_desk.orchestration.records import RunStatus
from dispute_desk.telemetry.spans import Span, SpanKind
from dispute_desk.tickets import CaseInput, Turn
from dispute_desk.trace_view import TerminalTracer
from tests.conftest import linear_planner
from tests.test_openai_endpoint import StubServer
from tests.test_pipeline import GOOD


async def test_ad_hoc_case_runs_without_expectations_and_is_traced(make_desk) -> None:
    case = CaseInput(
        id="ASK-1",
        customer_id="C-1001",
        turns=[Turn(message="GigaMart charged me twice.")],
    )
    out = io.StringIO()
    desk = make_desk({**GOOD, Role.PLANNER: linear_planner()})
    run = await desk.run(case, observer=TerminalTracer(stream=out))
    text = out.getvalue()

    assert run.status is RunStatus.COMPLETED and run.kitaru_sessions == []
    assert "━━ turn 1" in text and "GigaMart charged me twice." in text
    for role in ("planner", "investigator", "eligibility", "policy_checker", "resolver"):
        assert f"▸ {role}" in text
    # Tool calls show their arguments and what came back.
    assert "tool get_transaction(transaction_id='T-9002')" in text
    assert '"merchant_name": "GigaMart"' in text
    assert "tool issue_provisional_credit(transaction_id='T-9002', amount='84.50'" in text
    assert '"reference": "PC-0001"' in text
    # Role outputs are summarised in words.
    assert "→ hand to investigator" in text
    assert "proposes file_chargeback(transaction_id=T-9002, reason_code=D12, amount=84.50)" in text
    assert "✓ approve issue_provisional_credit" in text
    assert "\033[" not in text  # no colour codes when not writing to a terminal


def test_long_results_are_shortened_unless_full() -> None:
    span = Span(
        run_id="r",
        ticket_id="t",
        trial=1,
        turn=1,
        role="investigator",
        kind=SpanKind.TOOL_CALL,
        name="list_transactions",
        started_at=datetime.now(UTC),
        attributes={
            "arguments": {"account_id": "A-2005"},
            "result": json.dumps({"transactions": [{"id": f"T-{i}"} for i in range(40)]}),
        },
    )
    short, full = io.StringIO(), io.StringIO()
    TerminalTracer(stream=short).on_span(span)
    TerminalTracer(stream=full, full=True).on_span(span)
    assert "tool list_transactions(account_id='A-2005')" in short.getvalue()
    assert "more lines; use --full" in short.getvalue() and "T-39" not in short.getvalue()
    assert "more lines" not in full.getvalue() and "T-39" in full.getvalue()


def test_span_attributes_carry_arguments_and_results(make_desk, tickets) -> None:
    import asyncio

    run = asyncio.run(make_desk({**GOOD, Role.PLANNER: linear_planner()}).run(tickets["T1-001"]))
    tool = next(s for s in run.spans if s.name == "file_chargeback")
    assert tool.attributes["arguments"]["reason_code"] == "D12"
    assert '"status":"executed"' in tool.attributes["result"]
    request = next(s for s in run.spans if s.role == "resolver" and s.attributes.get("tool_calls"))
    assert request.attributes["tool_calls"][0] == {
        "name": "issue_provisional_credit",
        "arguments": {"transaction_id": "T-9002", "amount": "84.50", "reason": "P-07"},
    }


@pytest.fixture
def stub_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A models.yaml pointing every role at a local stub server."""
    server = StubServer()
    monkeypatch.setenv("STUB_URL", server.url)
    monkeypatch.setenv("STUB_KEY", "k")
    monkeypatch.setenv("KITARU_ENABLED", "false")
    config = tmp_path / "models.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "profiles": {
                    "stub": {
                        "model": "stub-model",
                        "base_url_env": "STUB_URL",
                        "api_key_env": "STUB_KEY",
                        "pricing": {"input_per_mtok": 1, "output_per_mtok": 2},
                    }
                },
                "roles": {role.value: "stub" for role in Role},
            }
        )
    )
    yield server, config
    server.close()


def test_ask_command_end_to_end(stub_config, capsys: pytest.CaptureFixture[str]) -> None:
    server, config = stub_config
    server.tool_call("get_transaction", {"transaction_id": "T-9003"}, prompt=3000, completion=40)
    server.tool_call(
        "close_case",
        {"resolution_code": "pending_not_disputable", "summary": "pending"},
        prompt=3300,
        completion=40,
    )
    server.tool_call(
        "final_result", {"customer_message": "It is a pending hold."}, prompt=3500, completion=60
    )

    code = cli.main(
        [
            "ask",
            "QuickFuel is holding 150 euros, why?",
            "--customer",
            "C-1001",
            "--mode",
            "single",
            "--config",
            str(config),
        ]
    )
    out = capsys.readouterr().out

    assert code == 0
    assert "model: stub-model (stub), single mode" in out
    assert "tool get_transaction(transaction_id='T-9003')" in out and '"status": "pending"' in out
    assert "status: completed" in out and "case status: closed" in out
    assert "reply to customer (turn 1):\nIt is a pending hold." in out
    assert "ticket result" not in out  # ad-hoc queries are not scored
    # The customer's words and the case context reached the model.
    prompt = server.requests[0]["messages"][-1]["content"]
    assert "QuickFuel is holding 150 euros, why?" in prompt
    assert "Customer id on the ticket: C-1001" in prompt and "Authenticated: true" in prompt


def test_ask_reports_a_failed_run(stub_config, capsys: pytest.CaptureFixture[str]) -> None:
    server, config = stub_config
    server.queue.append((400, {"error": {"message": "model is not loaded"}}))
    code = cli.main(
        ["ask", "hello", "--mode", "single", "--config", str(config), "--unauthenticated"]
    )
    out = capsys.readouterr().out
    assert code == 1
    assert "status: endpoint_error" in out and "model is not loaded" in out
    assert "Authenticated: false" in server.requests[0]["messages"][-1]["content"]


def test_missing_endpoint_configuration_fails_before_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KITARU_ENABLED", "false")
    monkeypatch.delenv("UNSET_MODEL_URL", raising=False)
    config = tmp_path / "models.yaml"
    config.write_text(
        yaml.safe_dump(
            {
                "profiles": {
                    "base": {
                        "model": "m",
                        "base_url_env": "UNSET_MODEL_URL",
                        "api_key_env": "UNSET_MODEL_KEY",
                    }
                },
                "roles": {role.value: "base" for role in Role},
            }
        )
    )
    code = cli.main(["ask", "hello", "--config", str(config)])
    assert code == 2 and "UNSET_MODEL_URL is not set" in capsys.readouterr().err
