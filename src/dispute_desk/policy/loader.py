"""Load the dispute policy. The whole document goes into the agent's instructions."""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path


class Policy:
    def __init__(self, text: str) -> None:
        self.text = text.strip()
        if not self.rule_ids():
            raise ValueError("policy document contains no rules (expected **P-NN ...** entries)")

    def rule_ids(self) -> set[str]:
        return set(re.findall(r"\*\*(P-\d+[a-z]?)\b", self.text))


@lru_cache(maxsize=4)
def load_policy(path: Path) -> Policy:
    return Policy(path.read_text(encoding="utf-8"))
