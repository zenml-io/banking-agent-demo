"""Shared fixtures, including a scripted model.

No test talks to a real model. ``ScriptedFactory`` gives the agent a model that
follows a script, which lets the real desk, tools, store and evaluators run end
to end, deterministically.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ToolCallPart,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import Model
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.usage import RequestUsage

from dispute_desk.knowledge.base import KnowledgeBase
from dispute_desk.llm.models import InstrumentedModel
from dispute_desk.orchestration.pipeline import DisputeDesk
from dispute_desk.policy.loader import Policy, load_policy
from dispute_desk.settings import ModelProfile, Pricing, Settings
from dispute_desk.store.bank_store import SeedData
from dispute_desk.telemetry.spans import SpanRecorder
from dispute_desk.tickets import Ticket, load_tickets

ROOT = Path(__file__).resolve().parents[1]

Script = Callable[[list[ModelMessage], AgentInfo], ModelResponse]
ToolCall = tuple[str, dict[str, Any]]


# ------------------------------------------------------------ reading messages


def user_prompts(messages: list[ModelMessage]) -> list[str]:
    return [
        str(part.content)
        for message in messages
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, UserPromptPart)
    ]


def current_turn(messages: list[ModelMessage]) -> int:
    """Which customer turn the model is answering (1-based)."""
    return len(user_prompts(messages))


def step_in_turn(messages: list[ModelMessage]) -> int:
    """How many model responses have already been given in the current turn."""
    count = 0
    for message in reversed(messages):
        if isinstance(message, ModelResponse):
            count += 1
        elif any(isinstance(part, UserPromptPart) for part in message.parts):
            break
    return count


def tool_returns(messages: list[ModelMessage]) -> list[ToolReturnPart]:
    return [
        part for message in messages for part in message.parts if isinstance(part, ToolReturnPart)
    ]


# ------------------------------------------------------------ writing responses


def calls(*items: ToolCall) -> ModelResponse:
    return _respond(*(ToolCallPart(tool_name=name, args=args) for name, args in items))


def final(info: AgentInfo, reply: str, rationale: str = "Decided per policy.") -> ModelResponse:
    args = {"rationale": rationale, "customer_message": reply}
    return _respond(ToolCallPart(tool_name=info.output_tools[0].name, args=args))


def _respond(*parts: ToolCallPart) -> ModelResponse:
    return ModelResponse(
        parts=list(parts), usage=RequestUsage(input_tokens=1000, output_tokens=200)
    )


def scripted(*turns: tuple[Sequence[Sequence[ToolCall]], str]) -> Script:
    """A model that, per turn, makes the given batches of tool calls, then replies.

    ``scripted(([[a, b], [c]], "Done."))`` calls tools a and b together, then c, then
    returns the result with reply "Done.". Give one ``(batches, reply)`` per turn.
    """

    def script(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        batches, reply = turns[current_turn(messages) - 1]
        step = step_in_turn(messages)
        if step < len(batches):
            return calls(*batches[step])
        return final(info, reply)

    return script


class ScriptedFactory:
    """A ModelFactory whose model follows a script."""

    def __init__(self, script: Script, settings: Settings) -> None:
        self._script = script
        self._settings = settings

    def build(self, recorder: SpanRecorder) -> Model:
        return InstrumentedModel(
            FunctionModel(self._script, model_name=self._settings.active.model),
            recorder=recorder,
            profile_name=self._settings.profile,
            pricing=self._settings.active.pricing,
        )


# ------------------------------------------------------------------- fixtures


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
        profile="base",
    )


@pytest.fixture
def make_desk(settings: Settings, policy: Policy, seed: SeedData, knowledge: KnowledgeBase):
    def factory(script: Script, custom: Settings | None = None) -> DisputeDesk:
        s = custom or settings
        return DisputeDesk(
            settings=s,
            model_factory=ScriptedFactory(script, s),
            policy=policy,
            seed=seed,
            knowledge=knowledge,
        )

    return factory
