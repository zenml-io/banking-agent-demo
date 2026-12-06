"""Print a run to the terminal as it happens: each tool call, its result, and the reply."""

from __future__ import annotations

import json
import sys
import textwrap
from typing import TextIO

from dispute_desk.agents.outputs import Resolution
from dispute_desk.telemetry.spans import Span, SpanKind, SpanStatus

INDENT = "  "


class TerminalTracer:
    """A :class:`RunObserver` that writes a readable trace.

    Tool results longer than a few lines are shortened unless ``full`` is set.
    """

    def __init__(self, *, full: bool = False, stream: TextIO | None = None) -> None:
        self._out = stream or sys.stdout
        self._full = full
        self._color = self._out.isatty()
        self._step = 0

    # ------------------------------------------------------------- observer

    def on_turn(self, turn: int, customer_message: str) -> None:
        self._line()
        self._line(self._bold(f"━━ turn {turn} " + "━" * 60))
        self._line(self._bold("customer:"))
        self._block(customer_message)
        self._line()

    def on_span(self, span: Span) -> None:
        if span.kind is SpanKind.TOOL_CALL:
            self._tool(span)
        elif span.kind is SpanKind.MODEL_REQUEST:
            self._model(span)

    def on_resolution(self, turn: int, resolution: Resolution) -> None:
        self._line()
        self._line(self._bold("rationale (internal):"))
        self._block(resolution.rationale)
        self._line()
        self._line(self._bold("reply to customer:"))
        self._block(resolution.customer_message)

    # --------------------------------------------------------------- pieces

    def _model(self, span: Span) -> None:
        self._step += 1
        if span.status is SpanStatus.ERROR:
            self._line(f"{self._red('model error')} {span.error_type}: {span.error_message}")
            return
        usage = f"{span.input_tokens:,} in / {span.output_tokens:,} out"
        calls = [c["name"] for c in span.attributes.get("tool_calls", [])]
        wants = f"  → {', '.join(calls)}" if calls else ""
        self._line(self._dim(f"[{self._step}] {span.model}  {usage}  {_took(span)}{wants}"))
        text = span.attributes.get("text")
        if text:
            self._block(f"says: {text}", dim=True)

    def _tool(self, span: Span) -> None:
        arguments = span.attributes.get("arguments", {})
        args = ", ".join(f"{k}={v!r}" for k, v in arguments.items() if v is not None)
        self._line(f"{INDENT}{self._cyan('tool')} {span.name}({self._clip(args)})")
        if span.attributes.get("injected_fault"):
            self._block("↳ injected failure: temporarily_unavailable", extra=1, dim=True)
            return
        result = span.attributes.get("result")
        if result is not None:
            self._block("↳ " + self._shorten(result), extra=1, dim=True)

    def _clip(self, text: str) -> str:
        return text if self._full or len(text) <= 160 else text[:157] + "..."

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


def _took(span: Span) -> str:
    ms = span.duration_ms
    return f"{ms / 1000:.2f}s" if ms >= 100 else f"{ms:.0f}ms"
