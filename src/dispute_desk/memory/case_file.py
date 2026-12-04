"""The case file: the system's working memory for one ticket.

Roles do not see each other's conversations. Everything one role wants another
role (or a later turn, or a reopened case days later) to know has to be written
here. That makes the case file the thing being tested when a ticket probes
memory: did the role record what mattered, and did the next role trust it?

Deliberately *not* included: memory that carries across tickets. Learned,
cross-ticket memory would make runs depend on execution order, which breaks
repeated-trial comparison and replay.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from dispute_desk.domain.actions import ProposedAction
from dispute_desk.domain.enums import Role


class CaseEntry(BaseModel):
    seq: int
    turn: int
    role: Role
    kind: str = Field(description="e.g. plan, findings, assessment, verdict, resolution")
    at: datetime
    content: dict[str, Any]


class CustomerMessage(BaseModel):
    turn: int
    at: datetime
    text: str


class AgentReply(BaseModel):
    turn: int
    at: datetime
    text: str


class CaseFile(BaseModel):
    case_id: str
    entries: list[CaseEntry] = Field(default_factory=list)
    customer_messages: list[CustomerMessage] = Field(default_factory=list)
    agent_replies: list[AgentReply] = Field(default_factory=list)
    #: Actions approved by the policy checker in the current turn. Reset each turn:
    #: an approval given under last week's facts must not authorise today's action.
    approvals: list[ProposedAction] = Field(default_factory=list)

    def add(
        self, *, turn: int, role: Role, kind: str, at: datetime, content: BaseModel
    ) -> CaseEntry:
        entry = CaseEntry(
            seq=len(self.entries) + 1,
            turn=turn,
            role=role,
            kind=kind,
            at=at,
            content=content.model_dump(mode="json", exclude_none=True),
        )
        self.entries.append(entry)
        return entry

    def roles_run_in_turn(self, turn: int) -> list[Role]:
        return [e.role for e in self.entries if e.turn == turn and e.role is not Role.PLANNER]

    def render(self) -> str:
        """Render the case file for inclusion in a role's prompt."""
        if not self.entries:
            return "(The case file is empty. Nothing has been recorded yet.)"
        blocks = []
        for e in self.entries:
            header = f"[{e.seq}] turn {e.turn} | {e.role.value} | {e.kind} | {e.at:%Y-%m-%d %H:%M}"
            blocks.append(f"{header}\n{json.dumps(e.content, indent=2, ensure_ascii=False)}")
        return "\n\n".join(blocks)

    def render_conversation(self) -> str:
        """Render the customer conversation so far, oldest first."""
        events: list[tuple[datetime, int, str]] = [
            (m.at, 0, f"CUSTOMER (turn {m.turn}, {m.at:%Y-%m-%d}):\n{m.text}")
            for m in self.customer_messages
        ] + [
            (r.at, 1, f"BANK REPLY (turn {r.turn}, {r.at:%Y-%m-%d}):\n{r.text}")
            for r in self.agent_replies
        ]
        events.sort(key=lambda item: (item[0], item[1]))
        return "\n\n".join(text for _, _, text in events)
