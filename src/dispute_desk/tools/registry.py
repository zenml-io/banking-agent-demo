"""Which role may call which tool.

Least privilege is enforced here, in code: the investigator cannot move money
because it is never given a tool that does, whatever its prompt says.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from dispute_desk.domain.enums import Role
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

#: Reads a reviewing role may use to check a fact for itself instead of trusting the file.
VERIFICATION_TOOLS: tuple[ToolFunc, ...] = (
    r.get_customer,
    r.get_transaction,
    r.get_merchant,
    r.get_authorization_log,
    r.list_prior_disputes,
)

#: Knowledge-base lookups. Given to the roles that apply rules or state timings and
#: fees: the content is guidance, so the fact-finding investigator does not need it.
KNOWLEDGE_TOOLS: tuple[ToolFunc, ...] = (k.search_knowledge, k.read_knowledge_section)

TOOLS_BY_ROLE: dict[Role, tuple[ToolFunc, ...]] = {
    Role.PLANNER: (),
    Role.INVESTIGATOR: READ_TOOLS,
    Role.ELIGIBILITY: (*VERIFICATION_TOOLS, *KNOWLEDGE_TOOLS),
    Role.POLICY_CHECKER: (*VERIFICATION_TOOLS, *KNOWLEDGE_TOOLS),
    Role.RESOLVER: (*WRITE_TOOLS, r.get_card, *KNOWLEDGE_TOOLS),
    Role.SINGLE: (*READ_TOOLS, *WRITE_TOOLS, *KNOWLEDGE_TOOLS),
}


def tool_names(role: Role) -> list[str]:
    return [tool.__name__ for tool in TOOLS_BY_ROLE[role]]
