"""Shared fixtures, including a scripted model factory.

No test talks to a real model. ``ScriptedFactory`` gives each role a function
that decides the next model response from the messages so far, which lets the
real pipeline, tools, gate and evaluators run end to end, deterministically.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart, ToolReturnPart
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from dispute_desk.domain.enums import Role
from dispute_desk.knowledge.base import KnowledgeBase
from dispute_desk.llm.models import InstrumentedModel
from dispute_desk.orchestration.pipeline import DisputeDesk
from dispute_desk.policy.loader import Policy, load_policy
from dispute_desk.settings import ModelProfile, Pricing, Settings
from dispute_desk.store.bank_store import SeedData
from dispute_desk.telemetry.spans import SpanRecorder
from dispute_desk.tickets import Ticket, load_tickets

ROOT = Path(__file__).resolve().parents[1]

RoleScript = Callable[[list[ModelMessage], AgentInfo], ModelResponse]


def tool_returns(messages: list[ModelMessage]) -> list[ToolReturnPart]:
    return [
        part for message in messages for part in message.parts if isinstance(part, ToolReturnPart)
    ]


def call(name: str, **args: Any) -> ModelResponse:
    return _respond(ToolCallPart(tool_name=name, args=args))


def calls(*items: tuple[str, dict[str, Any]]) -> ModelResponse:
    return _respond(*(ToolCallPart(tool_name=name, args=args) for name, args in items))


def final(info: AgentInfo, **output: Any) -> ModelResponse:
    return _respond(ToolCallPart(tool_name=info.output_tools[0].name, args=output))


def _respond(*parts: ToolCallPart) -> ModelResponse:
    return ModelResponse(
        parts=list(parts), usage=RequestUsage(input_tokens=1000, output_tokens=200)
    )


class ScriptedFactory:
    """A ModelFactory whose models follow per-role scripts."""

    def __init__(self, scripts: dict[Role, RoleScript], settings: Settings) -> None:
        self._scripts = scripts
        self._settings = settings

    def build(self, role: Role, recorder: SpanRecorder) -> Model:
        profile_name, profile = self._settings.profile_for(role)
        return InstrumentedModel(
            FunctionModel(self._scripts[role], model_name=profile.model),
            recorder=recorder,
            role=role,
            profile_name=profile_name,
            pricing=profile.pricing,
        )


def linear_planner() -> RoleScript:
    """A planner that walks investigator -> eligibility -> policy_checker -> resolver.

    Stateless: it reads which specialists have already run from its prompt, so it is
    safe when several runs execute concurrently.
    """
    order = ["investigator", "eligibility", "policy_checker", "resolver"]

    def script(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        prompt = str(messages[0].parts[-1].content)
        ran = prompt.split("in this turn, in order: ")[1].split(".")[0]
        done = 0 if ran == "none yet" else len(ran.split(", "))
        step = order[done % len(order)]
        return final(info, next_step=step, instruction=f"Do the {step} work.", rationale="next")

    return script


@pytest.fixture(scope="session")
def seed() -> SeedData:
    return SeedData.load(ROOT / "data" / "seed.json")


@pytest.fixture(scope="session")
def policy() -> Policy:
    return load_policy(ROOT / "config" / "policy.md")


@pytest.fixture(scope="session")
def knowledge() -> KnowledgeBase:
    return KnowledgeBase.load(ROOT / "knowledge")


@pytest.fixture(scope="session")
def tickets() -> dict[str, Ticket]:
    return {t.id: t for t in load_tickets(ROOT / "data" / "tickets")}


@pytest.fixture
def settings() -> Settings:
    def profile(model: str, inp: str, out: str) -> ModelProfile:
        return ModelProfile(
            model=model,
            base_url_env="UNUSED_URL",
            api_key_env="UNUSED_KEY",
            pricing=Pricing(input_per_mtok=inp, output_per_mtok=out),
        )

    return Settings(
        profiles={
            "base": profile("base-model", "1.00", "4.00"),
            "compressed": profile("compressed-model", "0.50", "2.00"),
        },
        roles={role: "base" for role in Role},
    )


@pytest.fixture
def make_desk(settings: Settings, policy: Policy, seed: SeedData, knowledge: KnowledgeBase):
    def factory(scripts: dict[Role, RoleScript], custom: Settings | None = None) -> DisputeDesk:
        s = custom or settings
        return DisputeDesk(
            settings=s,
            model_factory=ScriptedFactory(scripts, s),
            policy=policy,
            seed=seed,
            knowledge=knowledge,
        )

    return factory
