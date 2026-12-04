"""Print a run to the terminal as it happens: each role, tool call, result and reply."""

from __future__ import annotations

import json
import sys
import textwrap
from typing import Any, TextIO

from pydantic import BaseModel

from dispute_desk.agents.outputs import (
    EligibilityAssessment,
    InvestigationFindings,
    PlannerDecision,
    PolicyVerdict,
    Resolution,
)
from dispute_desk.domain.enums import Role
from dispute_desk.telemetry.spans import Span, SpanKind, SpanStatus

INDENT = "    "


class TerminalTracer:
    """A :class:`RunObserver` that writes a readable trace.

    ``full=False`` shortens long tool results to a few lines; ``full=True`` prints
    them whole.
    """

    def __init__(self, *, full: bool = False, stream: TextIO | None = None) -> None:
        self._out = stream or sys.stdout
        self._full = full
        self._color = self._out.isatty()

    # ------------------------------------------------------------- observer

    def on_turn(self, turn: int, customer_message: str) -> None:
        self._line()
        self._line(self._bold(f"━━ turn {turn} " + "━" * 60))
        self._line(self._bold("customer:"))
        self._block(customer_message)

    def on_role_start(self, role: Role, instruction: str | None) -> None:
        self._line()
        self._line(self._bold(f"▸ {role.value}"))
        if instruction:
            self._block(f"instruction: {instruction}", dim=True)

    def on_span(self, span: Span) -> None:
        if span.kind is SpanKind.TOOL_CALL:
            self._tool(span)
        elif span.kind is SpanKind.MODEL_REQUEST:
            self._model(span)

    def on_role_output(self, role: Role, output: BaseModel) -> None:
        for line in _summarise(output):
            self._block(line)

    # --------------------------------------------------------------- pieces

    def _tool(self, span: Span) -> None:
        args = ", ".join(f"{k}={v!r}" for k, v in span.attributes.get("arguments", {}).items())
        self._line(f"{INDENT}{self._cyan('tool')} {span.name}({args})  {self._dim(_ms(span))}")
        if span.attributes.get("injected_fault"):
            self._block("↳ injected failure: temporarily_unavailable", extra=1, dim=True)
            return
        result = span.attributes.get("result")
        if result is not None:
            self._block("↳ " + self._shorten(result), extra=1, dim=True)

    def _model(self, span: Span) -> None:
        if span.status is SpanStatus.ERROR:
            self._line(
                f"{INDENT}{self._red('model error')} {span.error_type}: {span.error_message}"
            )
            return
        usage = f"{span.input_tokens:,} in / {span.output_tokens:,} out"
        self._line(f"{INDENT}{self._dim(f'model {span.model}  {usage}  {_ms(span)}')}")
        text = span.attributes.get("text")
        if text:
            self._block(f"says: {text}", extra=1, dim=True)

    def _shorten(self, text: str) -> str:
        try:
            pretty = json.dumps(json.loads(text), indent=2, ensure_ascii=False)
        except ValueError:
            pretty = text
        lines = pretty.splitlines()
        if self._full or len(lines) <= 14:
            return pretty
        hidden = len(lines) - 12
        return "\n".join([*lines[:12], f"... ({hidden} more lines; use --full to see all)"])

    # ------------------------------------------------------------ rendering

    def _block(self, text: str, *, extra: int = 0, dim: bool = False) -> None:
        prefix = INDENT * (1 + extra)
        for raw in text.splitlines() or [""]:
            wrapped = textwrap.wrap(raw, width=100, subsequent_indent="  ") or [""]
            for line in wrapped:
                self._line(prefix + (self._dim(line) if dim else line))

    def _line(self, text: str = "") -> None:
        print(text, file=self._out, flush=True)

    def _style(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self._color else text

    def _bold(self, text: str) -> str:
        return self._style("1", text)

    def _dim(self, text: str) -> str:
        return self._style("2", text)

    def _cyan(self, text: str) -> str:
        return self._style("36", text)

    def _red(self, text: str) -> str:
        return self._style("31", text)


def _ms(span: Span) -> str:
    return (
        f"{span.duration_ms / 1000:.2f}s"
        if span.duration_ms >= 100
        else f"{span.duration_ms:.0f}ms"
    )


def _summarise(output: BaseModel) -> list[str]:
    """One short, readable summary per role output."""
    if isinstance(output, PlannerDecision):
        return [f"→ hand to {output.next_step.value}: {output.rationale}"]
    if isinstance(output, InvestigationFindings):
        lines = [f"findings: {output.summary}"]
        lines += [f"  • {fact.statement}  [{fact.source}]" for fact in output.facts]
        lines += [f"  ✗ not found: {item}" for item in output.not_found]
        return lines
    if isinstance(output, EligibilityAssessment):
        lines = []
        for item in output.items:
            rules = ", ".join(item.rules_applied)
            lines.append(
                f"assessment: {item.transaction_id or '(no transaction)'} "
                f"{item.dispute_type.value} → {item.outcome} [{rules}]"
            )
            lines.append(f"  {item.reasoning}")
        lines += [f"  proposes {action.describe()}" for action in output.proposed_actions]
        return lines or ["assessment: nothing to assess"]
    if isinstance(output, PolicyVerdict):
        lines = [
            f"{'✓ approve' if d.verdict == 'approve' else '✗ block  '} {d.action.describe()}"
            f"  [{', '.join(d.rule_ids)}] {d.reason}"
            for d in output.decisions
        ]
        lines += [f"+ adds     {action.describe()}" for action in output.missing_actions]
        return [*lines, f"verdict: {output.summary}"]
    if isinstance(output, Resolution):
        return [f"not completed: {item}" for item in output.actions_not_completed]
    return [json.dumps(_dump(output), ensure_ascii=False)[:500]]


def _dump(output: BaseModel) -> dict[str, Any]:
    return output.model_dump(mode="json", exclude_none=True)
