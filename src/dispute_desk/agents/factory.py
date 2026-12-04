"""Build the PydanticAI agent for a role.

A role is defined by four things, all resolved here: its prompt, the policy
sections it sees, the tools it may call, and its structured output type. The
model is injected, which is what makes a role's model swappable without
touching anything else.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic_ai import Agent, AgentRetries
from pydantic_ai.models import Model

from dispute_desk.agents.outputs import (
    EligibilityAssessment,
    InvestigationFindings,
    PlannerDecision,
    PolicyVerdict,
    Resolution,
)
from dispute_desk.domain.enums import Role
from dispute_desk.policy.loader import Policy
from dispute_desk.settings import Limits
from dispute_desk.tools.context import DeskDeps
from dispute_desk.tools.registry import TOOLS_BY_ROLE

PROMPT_DIR = Path(__file__).parent / "prompts"

OUTPUT_TYPES: dict[Role, type[BaseModel]] = {
    Role.PLANNER: PlannerDecision,
    Role.INVESTIGATOR: InvestigationFindings,
    Role.ELIGIBILITY: EligibilityAssessment,
    Role.POLICY_CHECKER: PolicyVerdict,
    Role.RESOLVER: Resolution,
    Role.SINGLE: Resolution,
}

#: The case-file entry kind each role's output is stored under.
ENTRY_KINDS: dict[Role, str] = {
    Role.PLANNER: "plan",
    Role.INVESTIGATOR: "findings",
    Role.ELIGIBILITY: "assessment",
    Role.POLICY_CHECKER: "verdict",
    Role.RESOLVER: "resolution",
    Role.SINGLE: "resolution",
}


@cache
def _prompt_template(role: Role) -> str:
    return (PROMPT_DIR / f"{role.value}.md").read_text(encoding="utf-8")


def instructions_for(role: Role, policy: Policy) -> str:
    # str.replace, not str.format: the policy text may contain braces.
    return _prompt_template(role).replace("{policy}", policy.for_role(role))


def build_agent(
    role: Role, model: Model, *, policy: Policy, limits: Limits
) -> Agent[DeskDeps, Any]:
    return Agent(
        model,
        name=role.value,
        deps_type=DeskDeps,
        output_type=OUTPUT_TYPES[role],
        instructions=instructions_for(role, policy),
        tools=list(TOOLS_BY_ROLE[role]),
        retries=AgentRetries(tools=limits.tool_retries, output=limits.output_retries),
    )
