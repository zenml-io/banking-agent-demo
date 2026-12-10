"""Configuration: model profiles, the active profile, runtime limits.

Everything a comparison needs to hold constant (temperature, limits, prompt) or
vary (which model runs the agent) is expressed here, so a run is fully described
by one resolved :class:`Settings` object that is saved next to its results.
"""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "models.yaml"
DEFAULT_POLICY = PROJECT_ROOT / "config" / "policy.md"
DEFAULT_KNOWLEDGE = PROJECT_ROOT / "knowledge"
DEFAULT_SEED = PROJECT_ROOT / "data" / "seed.json"
DEFAULT_TICKETS = PROJECT_ROOT / "data" / "tickets"


class Pricing(BaseModel):
    """USD per million tokens."""

    model_config = ConfigDict(extra="forbid")

    input_per_mtok: Decimal = Decimal("0")
    cached_input_per_mtok: Decimal | None = None
    output_per_mtok: Decimal = Decimal("0")

    def cost(self, *, input_tokens: int, cached_input_tokens: int, output_tokens: int) -> Decimal:
        cached_rate = (
            self.cached_input_per_mtok
            if self.cached_input_per_mtok is not None
            else self.input_per_mtok
        )
        fresh_input = max(input_tokens - cached_input_tokens, 0)
        total = (
            fresh_input * self.input_per_mtok
            + cached_input_tokens * cached_rate
            + output_tokens * self.output_per_mtok
        )
        return total / Decimal(1_000_000)


class ModelProfile(BaseModel):
    """One servable model. Any OpenAI-compatible chat-completions endpoint works."""

    model_config = ConfigDict(extra="forbid")

    model: str
    base_url_env: str = Field(description="Name of the env var holding the endpoint URL")
    api_key_env: str = Field(description="Name of the env var holding the API key")
    pricing: Pricing = Pricing()
    temperature: float | None = 0.0
    max_tokens: int | None = 4096
    timeout_s: float = 120.0
    extra_body: dict[str, Any] = Field(
        default_factory=dict,
        description="Provider-specific request fields, e.g. reasoning effort",
    )

    def base_url(self) -> str:
        return _require_env(self.base_url_env)

    def api_key(self) -> str:
        return _require_env(self.api_key_env)


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: Model requests the agent may make while handling one customer turn.
    max_requests_per_turn: int = 30
    #: Retries when the structured result fails validation.
    output_retries: int = 2
    #: Retries when tool arguments fail validation.
    tool_retries: int = 2


class KitaruSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    agent: str | None = Field(
        default=None, description="Name or UUID of the Kitaru agent that runs are recorded to"
    )
    agent_version: int | None = Field(
        default=None,
        description="Agent version that sessions are recorded against. Default: the latest.",
    )

    @classmethod
    def from_env(cls) -> KitaruSettings:
        enabled = os.environ.get("KITARU_ENABLED", "").strip().lower() in {"1", "true", "yes"}
        version = os.environ.get("KITARU_AGENT_VERSION", "").strip()
        return cls(
            enabled=enabled,
            agent=os.environ.get("KITARU_AGENT", "").strip() or None,
            agent_version=int(version) if version else None,
        )


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profiles: dict[str, ModelProfile]
    profile: str = Field(description="Name of the profile that runs the agent")
    limits: Limits = Limits()
    kitaru: KitaruSettings = KitaruSettings()

    @model_validator(mode="after")
    def _profile_is_known(self) -> Settings:
        if self.profile not in self.profiles:
            raise ValueError(
                f"unknown profile {self.profile!r}; available: {sorted(self.profiles)}"
            )
        return self

    @property
    def active(self) -> ModelProfile:
        return self.profiles[self.profile]

    def profile_for_model(self, model: str) -> str | None:
        """The profile that runs ``model``, by model name. Provider prefixes are ignored,
        so ``openai-chat:quasar-1-2-358b`` finds the profile whose model is
        ``quasar-1-2-358b``."""
        name = model.rsplit(":", 1)[-1].strip()
        for profile_name, profile in self.profiles.items():
            if profile.model == name:
                return profile_name
        return None

    def pricing_for_model(self, model: str | None) -> Pricing:
        """Price table for ``model``; the active profile's if the model is not configured."""
        profile = self.profile_for_model(model) if model else None
        return self.profiles[profile].pricing if profile else self.active.pricing

    def with_profile(self, name: str | None) -> Settings:
        """Return a copy that runs the agent on profile ``name``. This is the model swap."""
        if name is None:
            return self
        return Settings.model_validate({**self.model_dump(), "profile": name})


def load_settings(path: Path = DEFAULT_CONFIG, *, env_file: Path | None = None) -> Settings:
    load_env_file(env_file or PROJECT_ROOT / ".env")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw.setdefault("kitaru", KitaruSettings.from_env().model_dump())
    return Settings.model_validate(raw)


def load_env_file(path: Path) -> None:
    """Minimal ``.env`` loader. Existing environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(
            f"Environment variable {name} is not set. Copy .env.example to .env and fill it in."
        )
    return value
