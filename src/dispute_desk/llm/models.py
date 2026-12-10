"""Model construction and per-request instrumentation.

``ModelFactory`` is the seam that makes the agent model-agnostic: the desk asks
the factory for "the model" and never names a provider. Tests replace the
factory with scripted models; a model swap replaces the active profile.
"""

from __future__ import annotations

from typing import Protocol

from pydantic_ai.exceptions import ModelAPIError, ModelContextWindowExceededError
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models import Model, ModelRequestParameters
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings

from dispute_desk.settings import ModelProfile, Pricing, Settings
from dispute_desk.telemetry.spans import SpanKind, SpanRecorder


class EndpointError(RuntimeError):
    """The model endpoint failed (HTTP error, timeout, connection).

    Raised so the desk can label the run an infrastructure failure and keep it
    out of quality statistics: a 503 says nothing about model capability.
    """

    def __init__(self, profile: str, cause: BaseException) -> None:
        super().__init__(f"{profile} endpoint failed: {cause}")
        self.profile = profile
        self.cause = cause


class InstrumentedModel(WrapperModel):
    """Records one span per model request: latency, tokens, cost, errors."""

    def __init__(
        self, wrapped: Model, *, recorder: SpanRecorder, profile_name: str, pricing: Pricing
    ) -> None:
        super().__init__(wrapped)
        self._recorder = recorder
        self._profile_name = profile_name
        self._pricing = pricing

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        with self._recorder.span(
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
                raise EndpointError(self._profile_name, exc) from exc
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
                span.attributes["text"] = text
            return response


class ModelFactory(Protocol):
    def build(self, recorder: SpanRecorder) -> Model:
        """Return the (instrumented) model for one run."""
        ...


class SettingsModelFactory:
    """Builds the OpenAI-compatible model for the active profile in settings."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._raw: Model | None = None

    def preflight(self) -> None:
        """Build the model now, so missing configuration fails once, up front."""
        self._raw_model()

    def _raw_model(self) -> Model:
        if self._raw is None:
            self._raw = _openai_compatible(self._settings.active)
        return self._raw

    def model_settings(self) -> ModelSettings:
        """The profile's request settings (timeout, temperature, max_tokens).

        Passed with every run as well as set on the model, so they still apply
        when a Kitaru replay substitutes the model.
        """
        return _request_settings(self._settings.active)

    def build(self, recorder: SpanRecorder) -> Model:
        return InstrumentedModel(
            self._raw_model(),
            recorder=recorder,
            profile_name=self._settings.profile,
            pricing=self._settings.active.pricing,
        )


def _request_settings(profile: ModelProfile) -> ModelSettings:
    settings = ModelSettings(timeout=profile.timeout_s)
    if profile.temperature is not None:
        settings["temperature"] = profile.temperature
    if profile.max_tokens is not None:
        settings["max_tokens"] = profile.max_tokens
    if profile.extra_body:
        settings["extra_body"] = profile.extra_body
    return settings


def _openai_compatible(profile: ModelProfile) -> Model:
    return OpenAIChatModel(
        profile.model,
        provider=OpenAIProvider(base_url=profile.base_url(), api_key=profile.api_key()),
        settings=_request_settings(profile),
    )
