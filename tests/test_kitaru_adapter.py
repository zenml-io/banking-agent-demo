"""Kitaru wiring. Unit tests here need no server; the live test at the bottom is opt-in.

To run the live test, point it at a Kitaru server that has a registered agent:

    KITARU_API_URL=... KITARU_API_KEY=... KITARU_TEST_AGENT=dispute-desk pytest -k live
"""

from __future__ import annotations

import os
import uuid

import pytest
from pydantic_ai.models.function import FunctionModel

from dispute_desk.agents.factory import build_agent
from dispute_desk.orchestration.records import RunStatus
from dispute_desk.settings import KitaruSettings, Limits
from tests.test_pipeline import GOOD

kitaru_adapter = pytest.importorskip("dispute_desk.telemetry.kitaru_adapter")


def test_settings_come_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KITARU_ENABLED", "true")
    monkeypatch.setenv("KITARU_AGENT", "dispute-desk")
    settings = KitaruSettings.from_env()
    assert settings.enabled and settings.agent == "dispute-desk"


def test_recording_is_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("KITARU_ENABLED", "KITARU_AGENT"):
        monkeypatch.delenv(name, raising=False)
    settings = KitaruSettings.from_env()
    assert not settings.enabled and settings.agent is None


def test_enabled_without_an_agent_explains_what_to_set() -> None:
    with pytest.raises(kitaru_adapter.KitaruSetupError, match="KITARU_AGENT"):
        kitaru_adapter.connect(KitaruSettings(enabled=True))


def test_unreachable_server_is_a_setup_error(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("kitaru")
    monkeypatch.setenv("KITARU_API_URL", "http://127.0.0.1:9")  # nothing listens here
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with pytest.raises(kitaru_adapter.KitaruSetupError):
        kitaru_adapter.connect(KitaruSettings(enabled=True, agent="dispute-desk"))


def test_agent_is_wrapped_for_recording(policy, settings) -> None:
    kitaru = pytest.importorskip("kitaru_pydantic_ai")
    connection = kitaru_adapter.KitaruConnection(
        server_url="http://example.invalid",
        dashboard_url=None,
        agent_id=uuid.uuid4(),
        agent_name="dispute-desk",
        agent_version_id=uuid.uuid4(),
        agent_version=1,
    )
    agent = build_agent(FunctionModel(lambda m, i: None), policy=policy, limits=Limits())
    wrapped = kitaru_adapter.wrap_for_kitaru(
        agent,
        connection=connection,
        settings=settings,
        session_name="T1-001/base/trial1/t1",
    )
    assert isinstance(wrapped, kitaru.KitaruAgent)
    # Sessions are recorded against a version: experiments compare by it.
    assert wrapped._agent_version_id == connection.agent_version_id is not None
    assert connection.sessions_url() is None  # no dashboard known


@pytest.mark.skipif(
    not (os.environ.get("KITARU_API_URL") and os.environ.get("KITARU_TEST_AGENT")),
    reason="set KITARU_API_URL and KITARU_TEST_AGENT to run against a live Kitaru server",
)
def test_live_run_is_recorded_as_one_session_per_turn(make_desk, tickets) -> None:
    """Runs scripted tickets with recording on and reads the sessions back."""
    import asyncio

    from kitaru.client.sync_client import KitaruSyncClient

    agent = os.environ["KITARU_TEST_AGENT"]
    connection = kitaru_adapter.connect(KitaruSettings(enabled=True, agent=agent))
    desk = make_desk(GOOD)
    desk.kitaru = connection
    case = tickets["T1-001"].model_copy(update={"id": f"LIVE-{uuid.uuid4().hex[:8]}"})
    run = asyncio.run(desk.run(case))

    assert run.status is RunStatus.COMPLETED, run.error_message
    assert run.kitaru_sessions == [f"{case.id}/base/trial1/t1"]  # one ticket, one session

    client = KitaruSyncClient()
    try:
        session = next(s for s in client.list_sessions(agent) if s.name == run.kitaru_sessions[0])
        assert session.status == "completed"
        nodes = [n.name for n in client.list_session_nodes(session.id)]
        assert nodes.count("model_request") == 3
        for tool in ("list_transactions", "search_knowledge", "file_chargeback", "close_case"):
            assert tool in nodes
    finally:
        client.close()
