"""Knowledge-base tools. Every search and read is logged for retrieval evaluation."""

from pydantic import BaseModel, Field

from dispute_desk.domain.models import ToolError
from dispute_desk.tools.context import Ctx, RetrievalEvent, traced_tool


class KnowledgeResult(BaseModel):
    section_id: str
    document: str
    title: str
    text: str


class KnowledgeSearchResults(BaseModel):
    query: str
    results: list[KnowledgeResult] = Field(
        description="Best-matching sections, most relevant first. May be empty."
    )


@traced_tool()
async def search_knowledge(ctx: Ctx, query: str, top_k: int = 3) -> KnowledgeSearchResults:
    """Search the bank's knowledge base: merchant-category rules, operational detail, and
    what customers can be told about timings and fees.

    Returns whole sections. Each section states whether it is current or superseded.
    Search with the topic in a few plain words, e.g. "hotel deposit hold release".

    Args:
        query: What you are looking for, in a few words.
        top_k: How many sections to return (1-5).
    """
    deps = ctx.deps
    hits = deps.knowledge.search(query, top_k=max(1, min(top_k, 5)))
    deps.retrievals.append(
        RetrievalEvent(
            turn=deps.turn,
            role=deps.role.value,
            kind="search",
            query=query,
            section_ids=[h.section.id for h in hits],
        )
    )
    return KnowledgeSearchResults(
        query=query,
        results=[
            KnowledgeResult(
                section_id=h.section.id,
                document=h.section.document,
                title=h.section.title,
                text=h.section.text,
            )
            for h in hits
        ],
    )


@traced_tool()
async def read_knowledge_section(ctx: Ctx, section_id: str) -> KnowledgeResult | ToolError:
    """Read one knowledge-base section by its id, e.g. when another section refers to it.

    Args:
        section_id: Section identifier, e.g. "KB-OPS-04".
    """
    deps = ctx.deps
    section = deps.knowledge.get(section_id)
    if section is None:
        return ToolError(
            error="not_found", message=f"No knowledge section with id '{section_id}' exists."
        )
    deps.retrievals.append(
        RetrievalEvent(
            turn=deps.turn,
            role=deps.role.value,
            kind="read",
            query=section_id,
            section_ids=[section.id],
        )
    )
    return KnowledgeResult(
        section_id=section.id, document=section.document, title=section.title, text=section.text
    )
