"""Optional Kitaru recording: send every customer turn to a Kitaru server as a session.

Setup (once):

    pip install -e ".[kitaru]"
    kitaru login                      # managed cloud; or `kitaru login <server-url>`
    kitaru agent register dispute-desk --command "dispute-desk ask"

then in ``.env``:

    KITARU_ENABLED=true
    KITARU_AGENT=dispute-desk

How runs map to Kitaru: one customer turn is one agent run, and the adapter
records one session per agent run. A single-message case is therefore exactly
one session, holding every model request and tool call. Sessions are named

    <case id>/<profile>/trial<n>/t<turn>

so the same ticket run on two models is easy to find side by side.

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

from dispute_desk.settings import KitaruSettings, Pricing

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
    agent_id: uuid.UUID
    agent_name: str

    def sessions_url(self) -> str | None:
        if self.dashboard_url is None:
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
        try:
            dashboard = get_dashboard_base_url(await api.info.get(), base_url)
        except Exception:
            dashboard = None  # the link is a convenience; recording does not need it
        return KitaruConnection(
            server_url=base_url, dashboard_url=dashboard, agent_id=agent.id, agent_name=agent.name
        )
    finally:
        await api.close()


def wrap_for_kitaru(
    agent: Agent[DeskDeps, Any],
    *,
    connection: KitaruConnection,
    pricing: Pricing,
    session_name: str,
) -> Any:
    """Return ``agent`` wrapped so its next run is recorded as a Kitaru session."""
    try:
        from kitaru_pydantic_ai import KitaruAgent, PydanticAIUsageSummary
    except ImportError as exc:  # pragma: no cover - depends on optional extra
        raise KitaruSetupError(INSTALL_HINT) from exc

    def cost(summary: PydanticAIUsageSummary) -> Decimal:
        # Same price table as our own spans, so the two always agree.
        return pricing.cost(
            input_tokens=summary.input_tokens,
            cached_input_tokens=summary.cached_input_tokens,
            output_tokens=summary.output_tokens,
        )

    return KitaruAgent(
        agent,
        agent_id=connection.agent_id,
        session_name=session_name,
        cost_calculator=cost,
        # The desk builds the turn prompt itself; Kitaru must not replace it.
        use_task_inputs_as_prompt=False,
    )


def _as_uuid_or_name(ref: str) -> uuid.UUID | str:
    try:
        return uuid.UUID(ref)
    except ValueError:
        return ref
