"""The agent's tools: 10 that read, 6 that act, 2 that search the knowledge base."""

from collections.abc import Awaitable, Callable
from typing import Any

from dispute_desk.tools import knowledge_tools as k
from dispute_desk.tools import read_tools as r
from dispute_desk.tools import write_tools as w

ToolFunc = Callable[..., Awaitable[Any]]

READ_TOOLS: tuple[ToolFunc, ...] = (
    r.get_customer,
    r.get_account,
    r.get_card,
    r.list_transactions,
    r.get_transaction,
    r.get_merchant,
    r.get_authorization_log,
    r.list_prior_disputes,
    r.get_dispute,
    r.get_contact_history,
)

WRITE_TOOLS: tuple[ToolFunc, ...] = (
    w.issue_provisional_credit,
    w.file_chargeback,
    w.block_card,
    w.reissue_card,
    w.escalate_to_human,
    w.close_case,
)

KNOWLEDGE_TOOLS: tuple[ToolFunc, ...] = (k.search_knowledge, k.read_knowledge_section)

ALL_TOOLS: tuple[ToolFunc, ...] = (*READ_TOOLS, *WRITE_TOOLS, *KNOWLEDGE_TOOLS)
