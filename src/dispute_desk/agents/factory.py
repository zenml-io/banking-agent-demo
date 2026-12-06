"""Build the agent.

The agent is one PydanticAI ``Agent``: a prompt with the whole policy, all 18
tools, and a structured result. The model is injected, so swapping the model
changes nothing else.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_ai import Agent, AgentRetries
from pydantic_ai.models import Model

from dispute_desk.agents.outputs import Resolution
from dispute_desk.policy.loader import Policy
from dispute_desk.settings import Limits
from dispute_desk.tools.context import DeskDeps
from dispute_desk.tools.registry import ALL_TOOLS

PROMPT_FILE = Path(__file__).parent / "prompts" / "agent.md"
AGENT_NAME = "dispute-desk"


@lru_cache(maxsize=1)
def _prompt_template() -> str:
    return PROMPT_FILE.read_text(encoding="utf-8")


def instructions(policy: Policy) -> str:
    # str.replace, not str.format: the policy text may contain braces.
    return _prompt_template().replace("{policy}", policy.text)


def build_agent(model: Model, *, policy: Policy, limits: Limits) -> Agent[DeskDeps, Resolution]:
    return Agent(
        model,
        name=AGENT_NAME,
        deps_type=DeskDeps,
        output_type=Resolution,
        instructions=instructions(policy),
        tools=list(ALL_TOOLS),
        retries=AgentRetries(tools=limits.tool_retries, output=limits.output_retries),
    )
