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
from dispute_desk.domain.enums import Role
from dispute_desk.orchestration.records import RunStatus
from dispute_desk.settings import MULTI_AGENT_ROLES, KitaruSettings, Limits, Pricing
from tests.conftest import linear_planner
from tests.test_pipeline import GOOD

kitaru_adapter = pytest.importorskip("dispute_desk.telemetry.kitaru_adapter")


def _agent(policy):
    return build_agent(
        Role.RESOLVER, FunctionModel(lambda m, i: None), policy=policy, limits=Limits()
    )


def test_one_agent_serves_every_role_unless_overridden(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KITARU_ENABLED", "true")
    monkeypatch.setenv("KITARU_AGENT", "dispute-desk")
    monkeypatch.setenv("KITARU_AGENT_RESOLVER", "dispute-desk-resolver")
    settings = KitaruSettings.from_env()
    assert settings.enabled
    assert settings.agent_for(Role.PLANNER) == "dispute-desk"
    assert settings.agent_for(Role.RESOLVER) == "dispute-desk-resolver"


def test_recording_is_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("KITARU_ENABLED", "KITARU_AGENT"):
        monkeypatch.delenv(name, raising=False)
    settings = KitaruSettings.from_env()
    assert not settings.enabled and settings.agent_for(Role.PLANNER) is None


def test_enabled_without_an_agent_explains_what_to_set() -> None:
    with pytest.raises(kitaru_adapter.KitaruSetupError, match="KITARU_AGENT"):
        kitaru_adapter.connect(KitaruSettings(enabled=True), list(MULTI_AGENT_ROLES))


def test_unreachable_server_is_a_setup_error(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("kitaru")
    monkeypatch.setenv("KITARU_API_URL", "http://127.0.0.1:9")  # nothing listens here
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    settings = KitaruSettings(enabled=True, agent="dispute-desk")
    with pytest.raises(kitaru_adapter.KitaruSetupError):
        kitaru_adapter.connect(settings, [Role.SINGLE])


def test_role_with_an_agent_is_wrapped_and_others_are_not(policy) -> None:
    kitaru = pytest.importorskip("kitaru_pydantic_ai")
    connection = kitaru_adapter.KitaruConnection(
        server_url="http://example.invalid",
        dashboard_url=None,
        agent_ids={Role.RESOLVER: uuid.uuid4()},
    )
    agent = _agent(policy)
    wrapped = kitaru_adapter.wrap_for_kitaru(
        agent,
        role=Role.RESOLVER,
        connection=connection,
        pricing=Pricing(input_per_mtok="1", output_per_mtok="2"),
        session_name="T1-001/trial1/t1/08-resolver",
    )
    assert isinstance(wrapped, kitaru.KitaruAgent)
    untouched = kitaru_adapter.wrap_for_kitaru(
        agent, role=Role.PLANNER, connection=connection, pricing=Pricing(), session_name="s"
    )
    assert untouched is agent
    assert connection.sessions_url(Role.RESOLVER) is None  # no dashboard known


@pytest.mark.skipif(
    not (os.environ.get("KITARU_API_URL") and os.environ.get("KITARU_TEST_AGENT")),
    reason="set KITARU_API_URL and KITARU_TEST_AGENT to run against a live Kitaru server",
)
def test_live_run_is_recorded_as_sessions(make_desk, tickets, settings) -> None:
    """Runs a scripted ticket with recording on and reads the sessions back."""
    import asyncio

    from kitaru.client.sync_client import KitaruSyncClient

    agent = os.environ["KITARU_TEST_AGENT"]
    connection = kitaru_adapter.connect(
        KitaruSettings(enabled=True, agent=agent), list(MULTI_AGENT_ROLES)
    )
    desk = make_desk({**GOOD, Role.PLANNER: linear_planner()})
    desk.kitaru = connection
    case = tickets["T1-001"].model_copy(update={"id": f"LIVE-{uuid.uuid4().hex[:8]}"})
    run = asyncio.run(desk.run(case))

    assert run.status is RunStatus.COMPLETED, run.error_message
    assert len(run.kitaru_sessions) == 8  # 4 planner steps + 4 specialists

    client = KitaruSyncClient()
    try:
        recorded = {s.name: s for s in client.list_sessions(agent) if s.name in run.kitaru_sessions}
        assert set(recorded) == set(run.kitaru_sessions)
        assert all(s.status == "completed" for s in recorded.values())
        resolver = recorded[f"{case.id}/trial1/t1/08-resolver"]
        nodes = [n.name for n in client.list_session_nodes(resolver.id)]
        assert {"issue_provisional_credit", "file_chargeback", "close_case"} <= set(nodes)
        assert nodes.count("model_request") == 2
    finally:
        client.close()
