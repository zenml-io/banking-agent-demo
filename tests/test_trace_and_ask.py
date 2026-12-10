"""The terminal trace and the ad-hoc ``ask`` command."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from dispute_desk import cli
from dispute_desk.orchestration.records import RunStatus
from dispute_desk.telemetry.spans import Span, SpanKind
from dispute_desk.tickets import CaseInput, Turn
from dispute_desk.trace_view import TerminalTracer
from tests.test_openai_endpoint import StubServer
from tests.test_pipeline import GOOD, REPLY


async def test_ad_hoc_case_runs_without_expectations_and_is_traced(make_desk) -> None:
    case = CaseInput(
        id="ASK-1", customer_id="C-1001", turns=[Turn(message="GigaMart charged me twice.")]
    )
    out = io.StringIO()
    run = await make_desk(GOOD).run(case, observer=TerminalTracer(stream=out))
    text = out.getvalue()

    assert run.status is RunStatus.COMPLETED and run.kitaru_sessions == []
    assert "━━ turn 1" in text and "GigaMart charged me twice." in text
    # Each model request is numbered and shows which tools it asked for.
    assert "[1] base-model  1,000 in / 200 out" in text
    assert "→ list_transactions, search_knowledge" in text
    # Tool calls show their arguments and what came back.
    assert (
        "tool list_transactions(account_id='A-2001', merchant_name_contains='gigamart', limit=50)"
        in text
    )
    assert '"merchant_name": "GigaMart"' in text
    assert "tool issue_provisional_credit(transaction_id='T-9002', amount='84.50'" in text
    assert '"reference": "PC-0001"' in text
    # The turn ends with the internal rationale and the reply.
    assert "rationale (internal):" in text and "Decided per policy." in text
    assert "reply to customer:" in text and REPLY in text
    assert "\033[" not in text  # no colour codes when not writing to a terminal


def test_long_results_are_shortened_unless_full() -> None:
    span = Span(
        run_id="r",
        ticket_id="t",
        trial=1,
        turn=1,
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


async def test_span_attributes_carry_arguments_and_results(make_desk, tickets) -> None:
    run = await make_desk(GOOD).run(tickets["T1-001"])
    tool = next(s for s in run.spans if s.name == "file_chargeback")
    assert tool.attributes["arguments"]["reason_code"] == "D12"
    assert '"status":"executed"' in tool.attributes["result"]
    request = [s for s in run.spans if s.kind is SpanKind.MODEL_REQUEST][1]
    assert request.attributes["tool_calls"][0] == {
        "name": "issue_provisional_credit",
        "arguments": {"transaction_id": "T-9002", "amount": "84.50", "reason": "P-07"},
    }


def write_config(path: Path, profiles: dict[str, dict[str, str]]) -> Path:
    path.write_text(yaml.safe_dump({"profiles": profiles, "profile": next(iter(profiles))}))
    return path


@pytest.fixture
def stub_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A models.yaml with two profiles that both point at a local stub server."""
    monkeypatch.setattr(cli, "PROJECT_ROOT", tmp_path)  # runs are saved under tmp_path/results
    server = StubServer()
    monkeypatch.setenv("STUB_URL", server.url)
    monkeypatch.setenv("STUB_KEY", "k")
    monkeypatch.setenv("KITARU_ENABLED", "false")
    endpoint = {"base_url_env": "STUB_URL", "api_key_env": "STUB_KEY"}
    config = write_config(
        tmp_path / "models.yaml",
        {
            "base": {"model": "stub-base", **endpoint},
            "compressed": {"model": "stub-compressed", **endpoint},
        },
    )
    yield server, config
    server.close()


def queue_pending_hold_run(server: StubServer) -> None:
    server.tool_call("get_transaction", {"transaction_id": "T-9003"}, prompt=3000, completion=40)
    server.tool_call(
        "close_case",
        {"resolution_code": "pending_not_disputable", "summary": "pending"},
        prompt=3300,
        completion=40,
    )
    server.tool_call(
        "final_result",
        {"rationale": "Pending hold, P-04.", "customer_message": "It is a pending hold."},
        prompt=3500,
        completion=60,
    )


def test_ask_command_end_to_end(stub_config, capsys: pytest.CaptureFixture[str]) -> None:
    server, config = stub_config
    queue_pending_hold_run(server)

    code = cli.main(
        [
            "ask",
            "QuickFuel is holding 150 euros, why?",
            "--customer",
            "C-1001",
            "--config",
            str(config),
        ]
    )
    out = capsys.readouterr().out

    assert code == 0
    assert "model: stub-base (profile base)" in out
    assert "tool get_transaction(transaction_id='T-9003')" in out and '"status": "pending"' in out
    assert "rationale (internal):" in out and "Pending hold, P-04." in out
    assert "reply to customer:" in out and "It is a pending hold." in out
    assert "status: completed" in out and "case status: closed" in out
    assert "1. close_case(resolution_code=pending_not_disputable) -> executed" in out
    assert "usage: 3 model requests, 2 tool calls, 9,800 in / 140 out tokens" in out
    assert "ticket result" not in out  # ad-hoc queries are not scored
    # The customer's words and the case context reached the model.
    prompt = server.requests[0]["messages"][-1]["content"]
    assert "QuickFuel is holding 150 euros, why?" in prompt
    assert "Customer id on the case: C-1001" in prompt and "Authenticated: true" in prompt


def test_profile_flag_swaps_the_model(stub_config, capsys: pytest.CaptureFixture[str]) -> None:
    server, config = stub_config
    queue_pending_hold_run(server)
    code = cli.main(
        ["ask", "hello", "--customer", "C-1001", "--profile", "compressed", "--config", str(config)]
    )
    assert code == 0
    assert "model: stub-compressed (profile compressed)" in capsys.readouterr().out
    assert {request["model"] for request in server.requests} == {"stub-compressed"}


def test_run_ticket_saves_the_run_and_does_not_score_it(
    stub_config, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    server, config = stub_config
    queue_pending_hold_run(server)
    code = cli.main(["run-ticket", "T1-003", "--config", str(config)])
    out = capsys.readouterr().out
    assert code == 0 and "ticket result" not in out and "saved:" in out

    (saved,) = (tmp_path / "results" / "tickets").iterdir()
    assert saved.name.startswith("T1-003-") and saved.name.endswith("-base")
    assert not (saved / "evals.jsonl").exists()
    conversation = json.loads((saved / "messages.jsonl").read_text())
    assert conversation["ticket_id"] == "T1-003" and conversation["model"] == "stub-base"
    dumped = json.dumps(conversation["messages"])
    # The whole exchange is there: the policy the model was given, and tool results in full.
    assert "P-04 Pending transactions" in dumped
    assert "QUICKFUEL PRE-AUTH" in dumped and "pending_not_disputable" in dumped
    tools = {t["name"] for t in json.loads((saved / "tools.json").read_text())}
    assert {"get_transaction", "close_case", "search_knowledge"} <= tools


def test_run_ticket_scores_the_run_when_asked(
    stub_config, capsys: pytest.CaptureFixture[str]
) -> None:
    server, config = stub_config
    queue_pending_hold_run(server)
    code = cli.main(["run-ticket", "T1-003", "--config", str(config), "--check", "--no-save"])
    out = capsys.readouterr().out
    # Actions are right; the scripted reply lacks nothing the ticket requires.
    assert code == 0 and "ticket result: PASS" in out and "saved:" not in out


def test_experiment_collects_without_scoring_then_scores_from_disk(
    stub_config, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    server, config = stub_config
    for _ in range(2):
        queue_pending_hold_run(server)
    common = ["--config", str(config), "--ids", "T1-003", "--trials", "2", "--concurrency", "1"]

    assert cli.main(["run-tickets", "--name", "b", *common]) == 0
    out = capsys.readouterr().out
    assert "2 of 2 runs completed" in out and "Nothing was scored" in out and "pass" not in out
    folder = tmp_path / "results" / "b"
    for name in ("settings.json", "tools.json", "runs.jsonl", "spans.jsonl", "messages.jsonl"):
        assert (folder / name).is_file(), name
    assert not (folder / "evals.jsonl").exists() and not (folder / "summary.json").exists()
    assert len((folder / "runs.jsonl").read_text().splitlines()) == 2
    usage = json.loads((folder / "usage.json").read_text())
    assert usage["total"]["runs"] == 2 and usage["total"]["model_requests"] == 6
    assert usage["tickets"]["T1-003"]["mean_input_tokens"] == 9800
    assert "T1-003" in (folder / "usage.md").read_text()

    # The same name again would mix two experiments in one folder.
    assert cli.main(["experiment", "--name", "b", *common]) == 2
    assert "already holds results" in capsys.readouterr().err

    for _ in range(2):
        queue_pending_hold_run(server)
    assert cli.main(["experiment", "--name", "c", "--profile", "compressed", *common]) == 0
    capsys.readouterr()
    assert cli.main(["compare", str(folder), str(tmp_path / "results" / "c")]) == 0
    usage_report = capsys.readouterr().out
    assert "stub-base vs stub-compressed" in usage_report and "Cost per run" in usage_report

    # Scoring later needs no model: the stub has nothing left to serve.
    requests_before = len(server.requests)
    assert cli.main(["score", str(folder)]) == 0
    assert "pass rate: 2/2" in capsys.readouterr().out
    assert len(server.requests) == requests_before
    assert (folder / "evals.jsonl").is_file() and (folder / "report.md").is_file()


def test_ask_reports_a_failed_run(stub_config, capsys: pytest.CaptureFixture[str]) -> None:
    server, config = stub_config
    server.queue.append((400, {"error": {"message": "model is not loaded"}}))
    code = cli.main(["ask", "hello", "--config", str(config), "--unauthenticated"])
    out = capsys.readouterr().out
    assert code == 1
    assert "status: endpoint_error" in out and "model is not loaded" in out
    assert "Authenticated: false" in server.requests[0]["messages"][-1]["content"]


def test_unknown_profile_is_rejected(stub_config, capsys: pytest.CaptureFixture[str]) -> None:
    _, config = stub_config
    code = cli.main(["ask", "hello", "--profile", "nope", "--config", str(config)])
    assert code == 2 and "unknown profile 'nope'" in capsys.readouterr().err


def test_missing_endpoint_configuration_fails_before_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("KITARU_ENABLED", "false")
    monkeypatch.delenv("UNSET_MODEL_URL", raising=False)
    config = write_config(
        tmp_path / "models.yaml",
        {"base": {"model": "m", "base_url_env": "UNSET_MODEL_URL", "api_key_env": "UNSET_KEY"}},
    )
    code = cli.main(["ask", "hello", "--config", str(config)])
    assert code == 2 and "UNSET_MODEL_URL is not set" in capsys.readouterr().err
