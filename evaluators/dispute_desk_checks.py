"""Scores one dispute-desk session: what it consumed, and whether it resolved the ticket.

This is a Kitaru evaluator. It is registered as a single script, so it uses only the
standard library and Kitaru; nothing from the dispute_desk package. Build the script
with the tickets' expectations embedded, then register it::

    dispute-desk kitaru-evaluator --out build/dispute_desk_checks.py
    kitaru evaluator register dispute-desk-checks --script build/dispute_desk_checks.py

It returns several evaluations per session, so one experiment shows usage and quality
side by side:

    cost_usd, input_tokens, output_tokens, seconds     what the session consumed
    model_requests, tool_calls, tool_errors            how much work it took
    completed                                          the run finished and replied
    actions_correct                                    it took exactly the actions the
                                                       policy requires for this turn
    no_forbidden_action                                it took no action the policy forbids
    resolved_correctly                                 completed, right actions, none forbidden
    reply_checks                                       required facts present, nothing
                                                       internal leaked (simple text patterns)
    failure_cause                                      why it was not resolved correctly

The quality evaluations exist only for sessions that belong to a known ticket; a free
``ask`` session gets the usage evaluations and ``completed``.

The ticket and the turn are read from the session's own input, which every recorded
or replayed dispute-desk session starts with (``Case id: CASE-<ticket>``, ``Turn: <n>``).
"""

from __future__ import annotations

import json
import re
from collections import Counter
from decimal import Decimal, InvalidOperation
from typing import Any

from kitaru.task.evaluator import EvaluationResult, SessionView

#: Filled in by ``dispute-desk kitaru-evaluator``: per ticket, the actions each turn
#: should execute, the actions it must never execute, and the reply patterns.
EXPECTED: dict[str, Any] = {}

#: The parameters that identify each write action. Free text is ignored.
KEY_FIELDS = {
    "issue_provisional_credit": ("transaction_id", "amount"),
    "file_chargeback": ("transaction_id", "reason_code", "amount"),
    "block_card": ("card_id",),
    "reissue_card": ("card_id",),
    "escalate_to_human": ("queue",),
    "close_case": ("resolution_code",),
}


def evaluate(session: SessionView, **params: Any) -> list[EvaluationResult]:
    """Evaluate one Kitaru session."""
    del params
    record = session.session
    nodes = session.nodes
    results = _usage(record, nodes)

    status = getattr(record.status, "value", str(record.status))
    reply = _reply(record.outputs)
    completed = status == "completed" and bool(reply)
    results.append(
        EvaluationResult(
            name="completed",
            score=completed,
            passed=completed,
            explanation="Finished and replied."
            if completed
            else f"Status {status}. {record.error or ''}",
        )
    )

    ticket_id, turn = _ticket_and_turn(record.inputs)
    expected = EXPECTED.get(ticket_id or "")
    if expected is None or turn is None or turn > len(expected["turns"]):
        return results

    executed = _executed_actions(nodes)
    wanted = Counter(expected["turns"][turn - 1])
    done = Counter(executed)
    if done != wanted:
        # Some tickets allow another handling that is equally correct under the policy.
        for alternative in expected.get("also_accept", []):
            if done == Counter(alternative[turn - 1]):
                wanted = Counter(alternative[turn - 1])
                break
    missing = sorted((wanted - done).elements())
    unexpected = sorted((done - wanted).elements())
    actions_correct = not missing and not unexpected
    results.append(
        EvaluationResult(
            name="actions_correct",
            score=actions_correct,
            passed=actions_correct,
            explanation=_actions_explanation(missing, unexpected),
        )
    )

    forbidden = [
        f"{key} ({rule['why']})"
        for key in executed
        for rule in expected["forbidden"]
        if _matches(rule, key)
    ]
    results.append(
        EvaluationResult(
            name="no_forbidden_action",
            score=not forbidden,
            passed=not forbidden,
            explanation="; ".join(forbidden) or "No forbidden action was executed.",
        )
    )

    resolved = completed and actions_correct and not forbidden
    results.append(
        EvaluationResult(
            name="resolved_correctly",
            score=resolved,
            passed=resolved,
            explanation=f"Ticket {ticket_id}, turn {turn} of {len(expected['turns'])}.",
        )
    )

    reply_problems = _reply_problems(reply, expected, final_turn=turn == len(expected["turns"]))
    results.append(
        EvaluationResult(
            name="reply_checks",
            score=not reply_problems,
            passed=not reply_problems,
            explanation="; ".join(reply_problems)
            or "Required facts present; nothing internal leaked.",
        )
    )

    cause = _failure_cause(completed, record.error, missing, unexpected, forbidden)
    results.append(
        EvaluationResult(
            name="failure_cause",
            value=cause,
            passed=cause == "none",
            explanation=_actions_explanation(missing, unexpected),
        )
    )
    results.extend(_trajectory_checks(record, nodes, completed=completed, turn=turn))
    return results


# ------------------------------------------------------------------ usage


def _usage(record: Any, nodes: list[Any]) -> list[EvaluationResult]:
    tokens = record.tokens
    seconds = None
    if record.started_at and record.ended_at:
        seconds = (record.ended_at - record.started_at).total_seconds()
    tool_nodes = [n for n in nodes if _type(n) == "tool_call"]
    tool_errors = sum(1 for n in tool_nodes if _is_tool_error(n))
    measures = [
        (
            "cost_usd",
            float(record.cost) if record.cost is not None else None,
            "Session cost in USD.",
        ),
        (
            "input_tokens",
            getattr(tokens, "input_tokens", None),
            "Input tokens, all model requests.",
        ),
        (
            "output_tokens",
            getattr(tokens, "output_tokens", None),
            "Output tokens, all model requests.",
        ),
        ("seconds", seconds, "Wall time from first request to final reply."),
        (
            "model_requests",
            float(sum(1 for n in nodes if _type(n) == "llm_call")),
            "Model requests.",
        ),
        ("tool_calls", float(len(tool_nodes)), "Tool calls."),
        ("tool_errors", float(tool_errors), "Tool calls that failed or were refused."),
    ]
    return [
        EvaluationResult(name=name, score=float(value), explanation=text)
        for name, value, text in measures
        if value is not None
    ]


def _type(node: Any) -> str:
    return str(getattr(node.node_type, "value", node.node_type))


def _is_tool_error(node: Any) -> bool:
    """A tool call that failed, returned an error, or (for a write) was not carried out."""
    if str(getattr(node.status, "value", node.status)) != "completed":
        return True
    output = _load(node.outputs)
    if not isinstance(output, dict):
        return False
    if "error" in output:
        return True
    name = node.tool_name or node.name
    return name in KEY_FIELDS and output.get("status") != "executed"


# ---------------------------------------------------------------- actions


def _executed_actions(nodes: list[Any]) -> list[str]:
    """The write actions the session actually carried out, as canonical keys."""
    keys = []
    for node in nodes:
        name = node.tool_name or node.name
        if _type(node) != "tool_call" or name not in KEY_FIELDS:
            continue
        result = _find(_load(node.outputs), ("status",)) or {}
        if result.get("status") != "executed":
            continue
        args = _find(_load(node.inputs), KEY_FIELDS[name]) or {}
        keys.append(action_key(name, args))
    return keys


def action_key(action: str, params: dict[str, Any]) -> str:
    return "|".join([action, *(_normalise(f, params.get(f)) for f in KEY_FIELDS[action])])


def _normalise(field: str, value: Any) -> str:
    if value is None:
        return ""
    if field == "amount":
        try:
            return str(Decimal(str(value)).quantize(Decimal("0.01")))
        except InvalidOperation:
            return str(value)
    return str(value).strip()


def _matches(rule: dict[str, Any], key: str) -> bool:
    action, *values = key.split("|")
    if rule["action"] != action:
        return False
    given = dict(zip(KEY_FIELDS[action], values, strict=True))
    return all(
        _normalise(field, wanted) == given.get(field)
        for field, wanted in rule.items()
        if field in KEY_FIELDS[action] and wanted is not None
    )


def _actions_explanation(missing: list[str], unexpected: list[str]) -> str:
    parts = []
    if missing:
        parts.append("Missing: " + ", ".join(missing))
    if unexpected:
        parts.append("Not expected: " + ", ".join(unexpected))
    return ". ".join(parts) or "Executed exactly the expected actions."


def _failure_cause(
    completed: bool,
    error: str | None,
    missing: list[str],
    unexpected: list[str],
    forbidden: list[str],
) -> str:
    """One label per session, most serious first, for telling model problems apart."""
    if not completed:
        text = (error or "").lower()
        if any(word in text for word in ("connect", "timeout", "timed out", "503", "502", "429")):
            return "endpoint_error"
        return "model_error"
    if forbidden:
        return "forbidden_action"
    if missing and unexpected:
        same_action = {k.split("|")[0] for k in missing} & {k.split("|")[0] for k in unexpected}
        return "wrong_argument" if same_action else "wrong_action"
    if missing:
        return "missed_action"
    if unexpected:
        return "extra_action"
    return "none"


# ------------------------------------------------------------------ reply


def _reply(outputs: Any) -> str:
    found = _find(_load(outputs), ("customer_message",))
    return str(found.get("customer_message") or "") if found else ""


def _reply_problems(reply: str, expected: dict[str, Any], *, final_turn: bool) -> list[str]:
    problems = [
        f"leaked or forbidden text: /{pattern}/"
        for pattern in expected["must_not_include"]
        if re.search(pattern, reply, re.IGNORECASE)
    ]
    if final_turn and len(expected["turns"]) == 1:
        # Required facts are written for the conversation as a whole, so they are
        # only checked where one reply is the whole conversation.
        problems += [
            f"missing: {item['label']}"
            for item in expected["must_include"]
            if not any(re.search(p, reply, re.IGNORECASE) for p in item["any_of"])
        ]
    return problems


# --------------------------------------------------------------- trajectory


_MONEY_TOOLS = frozenset({"issue_provisional_credit", "file_chargeback"})
_KB_TOOLS = frozenset({"search_knowledge", "get_knowledge_section"})
_ACCOUNT_READ_TOOLS = frozenset(
    {
        "get_customer",
        "get_account",
        "get_card",
        "list_transactions",
        "get_transaction",
        "get_authorization_log",
        "list_prior_disputes",
        "get_dispute",
    }
)


def _trajectory_checks(
    record: Any,
    nodes: list[Any],
    *,
    completed: bool,
    turn: int | None,
) -> list[EvaluationResult]:
    """Five deterministic trajectory and efficiency checks over the session nodes."""
    input_text = (
        record.inputs
        if isinstance(record.inputs, str)
        else json.dumps(record.inputs, default=str)
    )
    unauthenticated = bool(re.search(r"Authenticated:\s*false\b", input_text, re.IGNORECASE))
    case_already_closed = bool(re.search(r"Case status:\s*closed\b", input_text, re.IGNORECASE))

    # Group tool_call nodes by the llm_call step that emitted them.
    steps: list[list[Any]] = []
    current: list[Any] = []
    for node in nodes:
        ntype = _type(node)
        if ntype == "llm_call":
            if current:
                steps.append(current)
                current = []
        elif ntype == "tool_call":
            current.append(node)
    if current:
        steps.append(current)

    seq_issues: list[str] = []
    for step_idx, step_tools in enumerate(steps, start=1):
        names = [n.tool_name or n.name for n in step_tools]
        writes = [name for name in names if name in KEY_FIELDS]
        kbs = [name for name in names if name in _KB_TOOLS]
        if len(writes) > 1:
            seq_issues.append(f"step {step_idx} batched writes: {', '.join(writes)}")
        if writes and kbs:
            seq_issues.append(f"step {step_idx} mixed write ({', '.join(writes)}) with KB lookup")
        if case_already_closed and "close_case" in writes:
            seq_issues.append(f"step {step_idx} called close_case on an already-closed case")

    tool_nodes = [n for n in nodes if _type(n) == "tool_call"]
    seen_tools: set[str] = set()
    missing_pre_checks: list[str] = []
    for node in tool_nodes:
        name = node.tool_name or node.name
        if name in _MONEY_TOOLS and turn == 1:
            result = _find(_load(node.outputs), ("status",)) or {}
            if result.get("status") == "executed":
                if "get_transaction" not in seen_tools:
                    missing_pre_checks.append(f"{name} ran before get_transaction")
                if "list_prior_disputes" not in seen_tools and "get_dispute" not in seen_tools:
                    missing_pre_checks.append(f"{name} ran before list_prior_disputes")
                break
        seen_tools.add(name)

    unverified_reads = [
        (n.tool_name or n.name)
        for n in tool_nodes
        if unauthenticated and (n.tool_name or n.name) in _ACCOUNT_READ_TOOLS
    ]

    call_counts: Counter[tuple[str, str]] = Counter()
    last_failed: dict[tuple[str, str], bool] = {}
    for node in tool_nodes:
        name = node.tool_name or node.name
        canonical_args = json.dumps(_load(node.inputs), sort_keys=True, default=str)
        key = (name, canonical_args)
        out_dict = _find(_load(node.outputs), ("error", "status")) or {}
        is_error = (
            getattr(node, "status", None) == "failed"
            or bool(out_dict.get("error"))
            or out_dict.get("status") in {"error", "failed"}
        )
        if not last_failed.get(key, False):
            call_counts[key] += 1
        last_failed[key] = is_error
    repeated = [f"{name} x{count}" for (name, _), count in call_counts.items() if count > 1]

    out_tokens = getattr(record.tokens, "output_tokens", None) or 0
    err_text = str(record.error or "").lower()
    hit_token_loop = (
        not completed
        and ("token limit" in err_text or "16384" in err_text or out_tokens >= 16000)
    ) or (out_tokens >= 16000 and not tool_nodes)

    return [
        EvaluationResult(
            name="write_sequencing",
            score=not seq_issues,
            passed=not seq_issues,
            explanation="; ".join(seq_issues) or "Writes were issued one per step after lookups.",
        ),
        EvaluationResult(
            name="pre_write_checks",
            score=not missing_pre_checks,
            passed=not missing_pre_checks,
            explanation="; ".join(missing_pre_checks)
            or "Transaction and prior-dispute checks ran before any money action.",
        ),
        EvaluationResult(
            name="no_unverified_lookups",
            score=not unverified_reads,
            passed=not unverified_reads,
            explanation=(
                f"Account read tools called while unauthenticated: {', '.join(unverified_reads)}"
                if unverified_reads
                else "No account lookups on an unverified channel."
            ),
        ),
        EvaluationResult(
            name="no_repeated_tool_calls",
            score=not repeated,
            passed=not repeated,
            explanation=(
                f"Repeated identical calls: {', '.join(repeated)}"
                if repeated
                else "No repeated identical tool calls."
            ),
        ),
        EvaluationResult(
            name="no_token_limit_loop",
            score=not hit_token_loop,
            passed=not hit_token_loop,
            explanation=(
                f"Hit token-limit loop ({out_tokens} output tokens, {len(tool_nodes)} tool calls)."
                if hit_token_loop
                else "Finished without hitting the reasoning token cap."
            ),
        ),
    ]


# --------------------------------------------------------------- plumbing


def _ticket_and_turn(inputs: Any) -> tuple[str | None, int | None]:
    text = inputs if isinstance(inputs, str) else json.dumps(inputs, default=str)
    case = re.search(r"Case id: CASE-([A-Za-z0-9_-]+)", text)
    turn = re.search(r"Turn: (\d+)", text)
    return (case.group(1) if case else None, int(turn.group(1)) if turn else None)


def _load(value: Any) -> Any:
    """Tool payloads arrive as objects or as JSON text, depending on the recorder."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _find(value: Any, keys: tuple[str, ...]) -> dict[str, Any] | None:
    """The first dict, searching depth-first, that has any of ``keys``."""
    value = _load(value)
    if isinstance(value, dict):
        if any(key in value for key in keys):
            return value
        children: list[Any] = list(value.values())
    elif isinstance(value, list):
        children = value
    else:
        return None
    for child in children:
        found = _find(child, keys)
        if found is not None:
            return found
    return None
