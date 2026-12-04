"""The knowledge base: a few Markdown documents, split into sections and searchable.

Unlike the dispute policy, which is placed in the prompt, knowledge-base content
reaches a model only if the model searches for it. That makes three things
measurable that prompt-only policy cannot show:

* whether the model decides to look something up at all,
* whether its query surfaces the right section, and
* whether it uses what it found, including ignoring a superseded section that
  ranks alongside the current one.

Retrieval is plain BM25 over section text. It is deterministic and has no
dependencies, so a retrieval difference between two models comes from the
queries they write, not from the retriever. Swap in an embedding retriever by
implementing :class:`Retriever`.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field

_HEADING = re.compile(r"^## \[(KB-[A-Z]+-\d+)\]\s*(.+)$", re.MULTILINE)
_TOKEN = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    {
        "a", "an", "and", "are", "as", "at", "be", "by", "can", "do", "does", "for", "from",
        "has", "have", "how", "i", "if", "in", "is", "it", "my", "of", "on", "or", "that",
        "the", "this", "to", "was", "what", "when", "where", "which", "who", "will", "with",
        "you", "your",
    }
)  # fmt: skip


class Section(BaseModel):
    id: str = Field(description="Stable identifier, e.g. KB-MER-01")
    document: str = Field(description="File the section comes from")
    title: str
    text: str
    superseded: bool = False


class SearchHit(BaseModel):
    section: Section
    score: float


class Retriever(Protocol):
    def search(self, query: str, top_k: int) -> list[SearchHit]: ...


def tokenize(text: str) -> list[str]:
    """Lowercase, strip accents, drop stopwords, and fold simple plurals."""
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    tokens = []
    for token in _TOKEN.findall(folded):
        if token in _STOPWORDS:
            continue
        if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
            token = token[:-1]
        tokens.append(token)
    return tokens


class KnowledgeBase:
    """Sections plus a BM25 index over them."""

    K1 = 1.5
    B = 0.75

    def __init__(self, sections: list[Section]) -> None:
        ids = [s.id for s in sections]
        duplicates = {i for i in ids if ids.count(i) > 1}
        if duplicates:
            raise ValueError(f"duplicate knowledge section ids: {sorted(duplicates)}")
        self.sections = sections
        self._by_id = {s.id: s for s in sections}
        # Title terms are counted twice: a query that names the topic should find it.
        self._docs = [Counter(tokenize(f"{s.title} {s.title} {s.text}")) for s in sections]
        self._lengths = [sum(doc.values()) for doc in self._docs]
        self._avg_length = (sum(self._lengths) / len(self._lengths)) if sections else 0.0
        self._doc_freq: Counter[str] = Counter()
        for doc in self._docs:
            self._doc_freq.update(doc.keys())

    @classmethod
    def load(cls, directory: Path) -> KnowledgeBase:
        """Load every ``*.md`` file in ``directory``. Sections start at ``## [KB-...]``."""
        sections: list[Section] = []
        for path in sorted(directory.glob("*.md")):
            parts = _HEADING.split(path.read_text(encoding="utf-8"))
            # parts = [preamble, id1, title1, body1, id2, title2, body2, ...]
            for section_id, title, body in zip(parts[1::3], parts[2::3], parts[3::3], strict=True):
                text = body.strip()
                sections.append(
                    Section(
                        id=section_id,
                        document=path.name,
                        title=title.strip(),
                        text=text,
                        superseded=bool(re.search(r"^Status:\s*superseded", text, re.MULTILINE)),
                    )
                )
        return cls(sections)

    def get(self, section_id: str) -> Section | None:
        return self._by_id.get(section_id.strip().upper())

    def search(self, query: str, top_k: int = 3) -> list[SearchHit]:
        terms = tokenize(query)
        if not terms or not self.sections:
            return []
        n = len(self.sections)
        hits: list[SearchHit] = []
        for section, doc, length in zip(self.sections, self._docs, self._lengths, strict=True):
            score = 0.0
            for term in terms:
                freq = doc.get(term, 0)
                if not freq:
                    continue
                df = self._doc_freq[term]
                idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
                norm = freq + self.K1 * (1 - self.B + self.B * length / self._avg_length)
                score += idf * freq * (self.K1 + 1) / norm
            if score > 0:
                hits.append(SearchHit(section=section, score=round(score, 4)))
        hits.sort(key=lambda h: (-h.score, h.section.id))
        return hits[:top_k]
