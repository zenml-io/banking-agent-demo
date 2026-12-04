"""Load the policy document and hand each role only the sections it needs.

Sections are marked in the Markdown with ``<!-- section: name -->`` comments.
Giving a role the whole document when it needs two sections costs tokens on
every request and makes cost comparisons noisier, so the mapping is explicit.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from dispute_desk.domain.enums import Role

_SECTION = re.compile(r"<!--\s*section:\s*([a-z_]+)\s*-->")

ALL_SECTIONS = (
    "identity",
    "data",
    "eligibility",
    "fraud",
    "merchant",
    "codes",
    "care",
    "precedence",
    "knowledge",
    "communication",
)

SECTIONS_BY_ROLE: dict[Role, tuple[str, ...]] = {
    Role.PLANNER: ("identity",),
    Role.INVESTIGATOR: ("identity", "data"),
    Role.ELIGIBILITY: ALL_SECTIONS[:-1],
    Role.POLICY_CHECKER: ALL_SECTIONS[:-1],
    Role.RESOLVER: ("identity", "data", "codes", "knowledge", "communication"),
    Role.SINGLE: ALL_SECTIONS,
}


class Policy:
    def __init__(self, text: str) -> None:
        parts = _SECTION.split(text)
        # parts = [preamble, name1, body1, name2, body2, ...]
        self.preamble = parts[0].strip()
        self.sections: dict[str, str] = {
            name: body.strip() for name, body in zip(parts[1::2], parts[2::2], strict=True)
        }
        missing = set(ALL_SECTIONS) - set(self.sections)
        if missing:
            raise ValueError(f"policy document is missing sections: {sorted(missing)}")

    def for_role(self, role: Role) -> str:
        body = "\n\n".join(self.sections[name] for name in SECTIONS_BY_ROLE[role])
        return f"{self.preamble}\n\n{body}"

    def rule_ids(self) -> set[str]:
        return set(re.findall(r"\*\*(P-\d+[a-z]?)\b", "\n".join(self.sections.values())))


@lru_cache(maxsize=4)
def load_policy(path: Path) -> Policy:
    return Policy(path.read_text(encoding="utf-8"))
