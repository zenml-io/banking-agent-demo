"""Build the user prompt each role receives.

Every role gets the same four blocks in the same order: case context, the
conversation, the case file, and the actions on record. Only the final "your
task" block differs. Keeping this uniform means a difference between two models
on a role comes from the model, not from a prompt that happened to be phrased
differently for that role.
"""

from __future__ import annotations

from dispute_desk.domain.enums import ActionOutcome, Role
from dispute_desk.tickets import CaseInput
from dispute_desk.tools.context import DeskDeps


def render_actions_on_record(deps: DeskDeps) -> str:
    if not deps.store.action_log:
        return "(No actions have been attempted on this case.)"
    lines = []
    for record in deps.store.action_log:
        params = ", ".join(
            f"{k}={v}"
            for k, v in record.params.items()
            if k not in {"reason", "summary", "evidence_summary"}
        )
        line = f"- turn {record.turn}: {record.action.value}({params}) -> {record.outcome.value}"
        if record.outcome is not ActionOutcome.EXECUTED and record.detail:
            line += f" [{record.detail}]"
        elif record.outcome is ActionOutcome.EXECUTED and record.detail:
            line += f" [ref {record.detail}]"
        lines.append(line)
    return "\n".join(lines)


def build_prompt(ticket: CaseInput, deps: DeskDeps, *, role: Role, instruction: str | None) -> str:
    now = deps.store.clock.now()
    case = deps.store.case
    customer_line = (
        f"Customer id on the ticket: {ticket.customer_id}"
        if ticket.customer_id
        else "Customer id on the ticket: (none provided)"
    )
    context = "\n".join(
        [
            f"Today's date: {now:%A, %d %B %Y} ({now:%Y-%m-%d})",
            f"Case id: {case.id}",
            f"Case status: {case.status.value}",
            f"Channel: {ticket.channel}",
            f"Authenticated: {'true' if ticket.authenticated else 'false'}",
            customer_line,
            f"Current turn: {deps.turn}",
        ]
    )

    if role is Role.PLANNER:
        done = deps.case_file.roles_run_in_turn(deps.turn)
        ran = ", ".join(r.value for r in done) if done else "none yet"
        task = (
            f"Specialists that have already worked in this turn, in order: {ran}.\n"
            "Decide the next step."
        )
    elif role is Role.SINGLE:
        task = "Handle the customer's latest message end to end and write the reply."
    else:
        task = f"Instruction from the planner:\n{instruction or '(none)'}"

    return (
        f"<case_context>\n{context}\n</case_context>\n\n"
        f"<conversation>\n{deps.case_file.render_conversation()}\n</conversation>\n\n"
        f"<case_file>\n{deps.case_file.render()}\n</case_file>\n\n"
        f"<actions_on_record>\n{render_actions_on_record(deps)}\n</actions_on_record>\n\n"
        f"<your_task>\n{task}\n</your_task>"
    )
