"""Configuration: model profiles, per-role model assignment, runtime limits.

Everything a comparison needs to hold constant (temperature, limits, prompts)
or vary (which model serves which role) is expressed here, so an experiment is
fully described by one resolved :class:`Settings` object that is saved next to
its results.
"""

from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from dispute_desk.domain.enums import Role

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = PROJECT_ROOT / "config" / "models.yaml"
DEFAULT_POLICY = PROJECT_ROOT / "config" / "policy.md"
DEFAULT_KNOWLEDGE = PROJECT_ROOT / "knowledge"
DEFAULT_SEED = PROJECT_ROOT / "data" / "seed.json"
DEFAULT_TICKETS = PROJECT_ROOT / "data" / "tickets"

MULTI_AGENT_ROLES: tuple[Role, ...] = (
    Role.PLANNER,
    Role.INVESTIGATOR,
    Role.ELIGIBILITY,
    Role.POLICY_CHECKER,
    Role.RESOLVER,
)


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

    max_planner_steps: int = 10
    max_requests_per_role_run: int = 12
    output_retries: int = 2
    tool_retries: int = 2


class KitaruSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    agent: str | None = Field(
        default=None,
        description="Name or UUID of the Kitaru agent every role records to",
    )
    agent_ids: dict[Role, str] = Field(
        default_factory=dict,
        description="Optional per-role agents (name or UUID); these win over `agent`",
    )

    @classmethod
    def from_env(cls) -> KitaruSettings:
        enabled = os.environ.get("KITARU_ENABLED", "").strip().lower() in {"1", "true", "yes"}
        agent_ids = {
            role: value
            for role in Role
            if (value := os.environ.get(f"KITARU_AGENT_{role.name}", "").strip())
        }
        return cls(
            enabled=enabled,
            agent=os.environ.get("KITARU_AGENT", "").strip() or None,
            agent_ids=agent_ids,
        )

    def agent_for(self, role: Role) -> str | None:
        return self.agent_ids.get(role) or self.agent


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    profiles: dict[str, ModelProfile]
    roles: dict[Role, str] = Field(description="Which profile serves each role")
    limits: Limits = Limits()
    enforce_policy_gate: bool = True
    kitaru: KitaruSettings = KitaruSettings()

    @model_validator(mode="after")
    def _roles_reference_known_profiles(self) -> Settings:
        unknown = {p for p in self.roles.values() if p not in self.profiles}
        if unknown:
            raise ValueError(f"roles reference unknown profiles: {sorted(unknown)}")
        return self

    def profile_for(self, role: Role) -> tuple[str, ModelProfile]:
        name = self.roles[role]
        return name, self.profiles[name]

    def with_assignment(
        self, *, profile: str | None = None, role_overrides: dict[Role, str] | None = None
    ) -> Settings:
        """Return a copy where every role uses ``profile``, then apply per-role overrides.

        This is the model-swap switch: ``profile="compressed"`` moves the whole
        system, ``role_overrides={Role.RESOLVER: "compressed"}`` moves one role.
        """
        roles = dict(self.roles)
        if profile is not None:
            roles = {role: profile for role in Role}
        roles.update(role_overrides or {})
        return Settings.model_validate({**self.model_dump(), "roles": roles})

    def describe_assignment(self) -> str:
        return ", ".join(f"{role.value}={name}" for role, name in sorted(self.roles.items()))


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
