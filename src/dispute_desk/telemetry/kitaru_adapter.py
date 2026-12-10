"""Optional Kitaru recording: send every customer turn to a Kitaru server as a session.

Setup (once):

    pip install -e ".[kitaru]"
    kitaru login                      # managed cloud; or `kitaru login <server-url>`
    kitaru agent register dispute-desk --command "dispute-desk kitaru-run" \\
        --working-dir "$(pwd)"

The registered command is what a Kitaru worker starts to replay a session, so it
must be ``dispute-desk kitaru-run`` (see ``cli.py``), not ``ask``.

then in ``.env``:

    KITARU_ENABLED=true
    KITARU_AGENT=dispute-desk

How runs map to Kitaru: one customer turn is one agent run, and the adapter
records one session per agent run. A single-message case is therefore exactly
one session, holding every model request and tool call. Sessions are named

    <case id>/<profile>/trial<n>/t<turn>

Every session is recorded against an agent version (the latest, unless
``KITARU_AGENT_VERSION`` pins one). Experiments compare by version, and a
session without one cannot be replayed faithfully.

The server and credentials are resolved by the Kitaru SDK itself:
``KITARU_API_URL`` and ``KITARU_API_KEY`` if set, otherwise whatever
``kitaru login`` stored.

Recording is not best-effort. If the server cannot be reached when a turn
starts, the run raises before any model call and is reported as failed. This
module is imported only when Kitaru is enabled.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from dispute_desk.settings import KitaruSettings, Settings

if TYPE_CHECKING:
    from pydantic_ai import Agent

    from dispute_desk.tools.context import DeskDeps

INSTALL_HINT = (
    "Kitaru recording is enabled but its packages are not installed. "
    'Run: pip install -e ".[kitaru]"'
)


class KitaruSetupError(RuntimeError):
    """Kitaru is enabled but cannot be used as configured."""


@dataclass
class KitaruConnection:
    """A verified connection: the server answered and the configured agent exists."""

    server_url: str
    dashboard_url: str | None
    agent_id: uuid.UUID | None
    agent_name: str
    #: The version sessions are recorded against. None only inside a worker task,
    #: where the server takes agent and version from the task itself.
    agent_version_id: uuid.UUID | None = None
    agent_version: int | None = None
    run_command: str | None = None

    def sessions_url(self) -> str | None:
        if self.dashboard_url is None or self.agent_id is None:
            return None
        from kitaru.client.dashboard_urls import get_agent_sessions_url

        return str(get_agent_sessions_url(self.dashboard_url, self.agent_id))


def connect(settings: KitaruSettings) -> KitaruConnection:
    """Check the server is reachable and resolve the agent (name or id) to its id.

    Call this once at start-up, outside any running event loop.

    Raises:
        KitaruSetupError: with a message that says what to fix.
    """
    return asyncio.run(_connect(settings))


async def _connect(settings: KitaruSettings) -> KitaruConnection:
    ref = settings.agent
    if not ref:
        raise KitaruSetupError(
            "KITARU_ENABLED is true but no agent is configured. Set KITARU_AGENT to the "
            "name or id of a registered agent (kitaru agent register <name>)."
        )
    try:
        from kitaru.client import KitaruAPIClient
        from kitaru.client.client import KitaruClient
        from kitaru.client.dashboard_urls import get_dashboard_base_url
        from kitaru.client.exceptions import KitaruClientError
    except ImportError as exc:
        raise KitaruSetupError(INSTALL_HINT) from exc

    try:
        api = KitaruAPIClient()
    except Exception as exc:
        raise KitaruSetupError(
            f"No Kitaru server is configured ({exc}). Run `kitaru login`, or set "
            "KITARU_API_URL and KITARU_API_KEY."
        ) from exc

    try:
        base_url = str(api.base_url)
        try:
            agent = await KitaruClient(api_client=api).get_agent(_as_uuid_or_name(ref))
        except KitaruClientError as exc:
            raise KitaruSetupError(
                f"Kitaru server {base_url} did not return agent '{ref}': {exc}. "
                f"Check `kitaru status`. If the agent does not exist, create it "
                f"with `kitaru agent register {ref}`."
            ) from exc
        except Exception as exc:  # connection refused, DNS, TLS, timeout
            raise KitaruSetupError(
                f"Could not reach the Kitaru server at {base_url}: {exc}. "
                "Check KITARU_API_URL or run `kitaru status`."
            ) from exc
        version = await _resolve_version(api, agent.id, agent.name, settings.agent_version)
        try:
            dashboard = get_dashboard_base_url(await api.info.get(), base_url)
        except Exception:
            dashboard = None  # the link is a convenience; recording does not need it
        return KitaruConnection(
            server_url=base_url,
            dashboard_url=dashboard,
            agent_id=agent.id,
            agent_name=agent.name,
            agent_version_id=version.id,
            agent_version=version.version,
            run_command=version.run_spec.command if version.run_spec else None,
        )
    finally:
        await api.close()


async def _resolve_version(api: Any, agent_id: uuid.UUID, name: str, wanted: int | None) -> Any:
    """The agent version to record against: ``wanted`` if given, otherwise the newest."""
    versions = [v async for v in api.agents.iter_versions(agent_id)]
    if not versions:
        raise KitaruSetupError(
            f"Agent '{name}' has no version. Register one with: "
            f'kitaru agent version register {name} --command "dispute-desk kitaru-run"'
        )
    if wanted is None:
        return max(versions, key=lambda v: v.version)
    for version in versions:
        if version.version == wanted:
            return version
    known = ", ".join(str(v.version) for v in sorted(versions, key=lambda v: v.version))
    raise KitaruSetupError(
        f"Agent '{name}' has no version {wanted} (KITARU_AGENT_VERSION). It has: {known}."
    )


def find_session_ids(connection: KitaruConnection, names: list[str]) -> dict[str, str]:
    """Look up the ids of sessions just recorded, by their names (newest wins).

    Used to write the list of baseline sessions a Kitaru cohort is created from.
    """
    wanted = set(names)

    async def fetch() -> dict[str, str]:
        from kitaru.client import KitaruAPIClient

        api = KitaruAPIClient()
        found: dict[str, str] = {}
        try:
            async for session in api.sessions.iter():
                if session.agent_id != connection.agent_id or session.name not in wanted:
                    continue
                found.setdefault(session.name, str(session.id))  # newest first
                if len(found) == len(wanted):
                    break
        finally:
            await api.close()
        return found

    return asyncio.run(fetch())


def task_connection() -> KitaruConnection:
    """The connection to use inside a Kitaru worker task (a replay).

    The worker passes the server address and a task-scoped token in the
    environment, and the server takes the agent and its version from the task,
    so nothing is looked up here.
    """
    try:
        from kitaru.client import KitaruAPIClient
    except ImportError as exc:
        raise KitaruSetupError(INSTALL_HINT) from exc
    return KitaruConnection(
        server_url=str(KitaruAPIClient().base_url),
        dashboard_url=None,
        agent_id=None,
        agent_name="(from the worker task)",
    )


def replay_model_override() -> str | None:
    """The model a replay asks for instead of the recorded one, if any.

    Returns None outside a replay, and for a replay that changes no model.
    A per-model map is reduced to its single target; a map with several
    different targets is rejected because this agent runs on one model.
    """
    import os

    replay_id = os.environ.get("KITARU_REPLAY_ID", "").strip()
    if not replay_id:
        return None

    async def fetch() -> Any:
        from kitaru.client import KitaruAPIClient

        api = KitaruAPIClient()
        try:
            return await api.replays.get(uuid.UUID(replay_id))
        finally:
            await api.close()

    override = (asyncio.run(fetch())).override
    model = getattr(override, "model", None) if override is not None else None
    if model is None or isinstance(model, str):
        return model
    targets = sorted(set(model.values()))
    if len(targets) > 1:
        raise KitaruSetupError(
            f"The replay maps models to several targets ({targets}); this agent uses one model."
        )
    return targets[0] if targets else None


def wrap_for_kitaru(
    agent: Agent[DeskDeps, Any],
    *,
    connection: KitaruConnection,
    settings: Settings,
    session_name: str | None,
) -> Any:
    """Return ``agent`` wrapped so its next run is recorded as a Kitaru session."""
    try:
        from kitaru_pydantic_ai import KitaruAgent, PydanticAIUsageSummary
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise KitaruSetupError(INSTALL_HINT) from exc

    def cost(summary: PydanticAIUsageSummary) -> Decimal:
        # Priced by the model that actually answered, from the same table as our own
        # spans. In a replay with a model override that is the override's model.
        pricing = settings.pricing_for_model(getattr(summary, "model", None))
        return pricing.cost(
            input_tokens=summary.input_tokens,
            cached_input_tokens=summary.cached_input_tokens,
            output_tokens=summary.output_tokens,
        )

    return KitaruAgent(
        agent,
        agent_id=connection.agent_id,
        agent_version_id=connection.agent_version_id,
        session_name=session_name,
        cost_calculator=cost,
        # The desk builds the turn prompt itself, from the live state of the case;
        # Kitaru must not replace it, in a recording or in a replay.
        use_task_inputs_as_prompt=False,
    )


def _as_uuid_or_name(ref: str) -> uuid.UUID | str:
    try:
        return uuid.UUID(ref)
    except ValueError:
        return ref
