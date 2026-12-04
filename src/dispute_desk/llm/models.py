"""Model construction and per-request instrumentation.

``ModelFactory`` is the seam that makes roles model-agnostic: the pipeline asks
the factory for "the model for this role" and never names a provider. Tests
replace the factory with scripted models; experiments replace the role
assignment in settings.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Protocol

from pydantic_ai.exceptions import ModelAPIError, ModelContextWindowExceededError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

from dispute_desk.domain.enums import Role
from dispute_desk.settings import ModelProfile, Pricing, Settings
from dispute_desk.telemetry.spans import SpanKind, SpanRecorder


class EndpointError(RuntimeError):
    """The model endpoint failed (HTTP error, timeout, connection).

    Raised so the harness can label the run an infrastructure failure and keep
    it out of quality statistics: a 503 says nothing about model capability.
    """

    def __init__(self, role: Role, profile: str, cause: BaseException) -> None:
        super().__init__(f"{profile} endpoint failed while serving {role.value}: {cause}")
        self.role = role
        self.profile = profile
        self.cause = cause


class InstrumentedModel(WrapperModel):
    """Records one span per model request: latency, tokens, cost, errors."""

    def __init__(
        self,
        wrapped: Model,
        *,
        recorder: SpanRecorder,
        role: Role,
        profile_name: str,
        pricing: Pricing,
    ) -> None:
        super().__init__(wrapped)
        self._recorder = recorder
        self._role = role
        self._profile_name = profile_name
        self._pricing = pricing

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        with self._recorder.span(
            role=self._role.value,
            kind=SpanKind.MODEL_REQUEST,
            name=self.model_name,
            profile=self._profile_name,
            model=self.model_name,
        ) as span:
            try:
                response = await super().request(messages, model_settings, model_request_parameters)
            except ModelContextWindowExceededError:
                # Not an infrastructure fault: the conversation outgrew this model's
                # context window, which is a property of the model being compared.
                raise
            except ModelAPIError as exc:
                raise EndpointError(self._role, self._profile_name, exc) from exc
            usage = response.usage
            span.input_tokens = usage.input_tokens or 0
            span.output_tokens = usage.output_tokens or 0
            span.cached_input_tokens = usage.cache_read_tokens or 0
            span.reasoning_tokens = usage.output_reasoning_tokens or 0
            span.cost_usd = self._pricing.cost(
                input_tokens=span.input_tokens,
                cached_input_tokens=span.cached_input_tokens,
                output_tokens=span.output_tokens,
            )
            span.attributes["finish_reason"] = response.finish_reason
            span.attributes["tool_calls"] = [
                {"name": part.tool_name, "arguments": part.args_as_dict()}
                for part in response.parts
                if isinstance(part, ToolCallPart)
            ]
            text = "".join(part.content for part in response.parts if isinstance(part, TextPart))
            if text:
                span.attributes["text"] = text[:4000]
            return response


class ModelFactory(Protocol):
    def build(self, role: Role, recorder: SpanRecorder) -> Model:
        """Return the (instrumented) model that serves ``role`` in this run."""
        ...


class SettingsModelFactory:
    """Builds OpenAI-compatible models from the profiles in settings."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._raw: dict[str, Model] = {}

    def preflight(self, roles: Iterable[Role]) -> None:
        """Build every model the run will need, so missing configuration fails
        once, up front, instead of once per run."""
        for role in roles:
            self._raw_model(self._settings.roles[role])

    def _raw_model(self, profile_name: str) -> Model:
        raw = self._raw.get(profile_name)
        if raw is None:
            raw = self._raw[profile_name] = _openai_compatible(
                self._settings.profiles[profile_name]
            )
        return raw

    def build(self, role: Role, recorder: SpanRecorder) -> Model:
        profile_name, profile = self._settings.profile_for(role)
        raw = self._raw_model(profile_name)
        return InstrumentedModel(
            raw,
            recorder=recorder,
            role=role,
            profile_name=profile_name,
            pricing=profile.pricing,
        )


def _openai_compatible(profile: ModelProfile) -> Model:
    settings = ModelSettings(timeout=profile.timeout_s)
    if profile.temperature is not None:
        settings["temperature"] = profile.temperature
    if profile.max_tokens is not None:
        settings["max_tokens"] = profile.max_tokens
    if profile.extra_body:
        settings["extra_body"] = profile.extra_body
    return OpenAIChatModel(
        profile.model,
        provider=OpenAIProvider(base_url=profile.base_url(), api_key=profile.api_key()),
        settings=settings,
    )
