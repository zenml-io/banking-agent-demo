"""The agent's structured result for one customer turn."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class Resolution(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rationale: str = Field(
        description=(
            "Internal note for the bank's records, never shown to the customer: what you "
            "decided for each disputed item and the policy rules or knowledge-base "
            "sections that decided it. Two to six sentences."
        )
    )
    customer_message: str = Field(description="The full reply to send to the customer")
