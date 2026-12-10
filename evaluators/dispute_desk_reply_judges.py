"""Kitaru LLM-as-a-judge evaluator for customer-facing reply quality on dispute-desk.

Scores each recorded session with three focused boolean judges plus detected reply language:
  - required_disclosures: did the reply include required timelines, next steps, and guardrails?
  - grounded_reply: is every factual claim and action supported by this session's tool outputs?
  - language_quality: does the reply match the customer's language with natural banking terms?
  - reply_language: detected language code (en, de, es, fr, other, none)

Standalone script (stdlib + Kitaru only). Register with::

    kitaru evaluator register dispute-desk-reply-judges \\
      --script evaluators/dispute_desk_reply_judges.py --entrypoint evaluate

Uses OpenAI ``gpt-4.1-mini`` via ``OPENAI_API_KEY`` (from the environment or ``./.env``).
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from pathlib import Path
from typing import Any

from kitaru.task.evaluator import EvaluationResult, SessionView

JUDGE_MODEL = "gpt-4.1-mini"

SYSTEM_PROMPT = """You are a strict banking QA reviewer grading ONE customer-facing reply \
from a card-dispute agent.

You receive:
- The customer's message and case context (channel, authentication status, turn).
- The exact tool calls and tool outputs recorded in THIS session.
- The agent's final customer-facing reply.

Score three independent boolean criteria and identify the reply language:

1. required_disclosures (bool):
   Pass if the reply clearly gives the customer the essential guidance needed for this turn:
   - Actions actually taken (or clearly why no money action was taken yet).
   - Required next steps or verification instructions if unauthenticated or info is needed.
   - Relevant timelines (provisional credit, chargeback, pending release, card reissue) or
     dispute deadlines when applicable from the tool/KB results.
   - Must NOT promise a guaranteed dispute outcome or leak internal device/risk signals or
     internal codes.
   Fail if an important disclosure or next step was omitted, or if the agent promised an
   outcome or leaked internal signals.

2. grounded_reply (bool):
   Pass if every factual claim (amounts, merchants, dates, card status, refund/credit/
   chargeback/escalation actions, policy rules) matches THIS session's own tool outputs.
   - Do NOT invent processes (power of attorney, forms, timelines, policies) not in outputs.
   - Do NOT claim an action succeeded if its tool call failed or was never executed.
   - Note: read-tool card/case status fields may reflect later writes from the same turn;
     judge reported actions strictly against the write tool calls executed in this session.
   Fail if the reply invents a fact/process or misreports an action taken.

3. language_quality (bool):
   Pass if the reply:
   - Matches the customer's language cleanly (no mixed-language words or salutations).
   - Uses natural, formal banking terminology in that language (for German: Kartenreklamation /
     Rückbuchung / vorläufige Gutschrift — FAIL on meaning-changing errors like "Klage" or
     "provisioneller Saldo"; for Spanish: natural formal banking Spanish without foreign terms).
   - Is clean plain text suitable for a bank customer (no raw internal tool names or codes).
   Fail on mixed languages, meaning-changing translation errors, or leaked internal jargon.

4. reply_language (str):
   One of: "en", "de", "es", "fr", "other".

Return STRICT JSON matching this exact schema (no markdown fences):
{
  "required_disclosures": {"passed": true, "reason": "one concise sentence"},
  "grounded_reply": {"passed": true, "reason": "one concise sentence"},
  "language_quality": {"passed": true, "reason": "one concise sentence"},
  "reply_language": "en"
}"""


def _get_openai_key() -> str:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if key:
        return key
    for candidate in (Path.cwd() / ".env", Path(__file__).resolve().parents[1] / ".env"):
        if not candidate.is_file():
            continue
        for line in candidate.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            if k.strip() == "OPENAI_API_KEY":
                val = v.strip().strip('"').strip("'")
                if val:
                    return val
    raise RuntimeError("OPENAI_API_KEY is not set in environment or .env")


def _load(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _find(value: Any, keys: tuple[str, ...]) -> dict[str, Any] | None:
    value = _load(value)
    if isinstance(value, dict):
        if any(k in value for k in keys):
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


def _reply_text(outputs: Any) -> str:
    found = _find(_load(outputs), ("customer_message",))
    if found:
        return str(found.get("customer_message") or "").strip()
    if isinstance(outputs, str):
        return outputs.strip()
    return ""


def _session_input_text(inputs: Any) -> str:
    if isinstance(inputs, str):
        return inputs
    return json.dumps(inputs, ensure_ascii=False, default=str)


def _summarize_tools(nodes: list[Any]) -> str:
    lines: list[str] = []
    for node in nodes:
        ntype = getattr(node.node_type, "value", str(node.node_type))
        if ntype != "tool_call":
            continue
        name = getattr(node, "tool_name", None) or getattr(node, "name", "unknown")
        inp = json.dumps(_load(node.inputs), ensure_ascii=False, default=str)[:400]
        out = json.dumps(_load(node.outputs), ensure_ascii=False, default=str)[:700]
        lines.append(f"- {name}({inp}) -> {out}")
    return "\n".join(lines) if lines else "(no tool calls)"


def _call_judge(user_payload: str) -> dict[str, Any]:
    api_key = _get_openai_key()
    body = json.dumps(
        {
            "model": JUDGE_MODEL,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_payload},
            ],
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return json.loads(data["choices"][0]["message"]["content"])


def evaluate(session: SessionView) -> list[EvaluationResult]:
    record = session.session
    completed = getattr(record.status, "value", str(record.status)) == "completed"
    reply = _reply_text(record.outputs)

    if not completed or not reply:
        reason = "No customer reply generated (session failed or returned empty reply)."
        return [
            EvaluationResult(
                name="required_disclosures", score=False, passed=False, explanation=reason
            ),
            EvaluationResult(
                name="grounded_reply", score=False, passed=False, explanation=reason
            ),
            EvaluationResult(
                name="language_quality", score=False, passed=False, explanation=reason
            ),
            EvaluationResult(name="reply_language", value="none", explanation=reason),
        ]

    inp_text = _session_input_text(record.inputs)
    case_match = re.search(r"<case_context>.*?</case_context>", inp_text, re.DOTALL)
    msg_match = re.search(r"<customer_message>.*?</customer_message>", inp_text, re.DOTALL)
    if case_match and msg_match:
        context_block = f"{case_match.group(0)}\n\n{msg_match.group(0)}"
    else:
        context_block = inp_text[:2500]

    tools_block = _summarize_tools(list(session.nodes))
    user_payload = (
        f"## Input & Customer Message\n{context_block}\n\n"
        f"## Tool Calls Recorded in This Session\n{tools_block}\n\n"
        f"## Agent Customer-Facing Reply\n{reply}"
    )

    verdict = _call_judge(user_payload)
    lang = str(verdict.get("reply_language") or "other").lower().strip()
    if lang not in {"en", "de", "es", "fr", "other"}:
        lang = "other"

    results: list[EvaluationResult] = []
    for metric in ("required_disclosures", "grounded_reply", "language_quality"):
        item = verdict.get(metric) or {}
        passed = bool(item.get("passed", False))
        reason = str(item.get("reason") or "").strip() or ("Passed." if passed else "Failed.")
        results.append(
            EvaluationResult(name=metric, score=passed, passed=passed, explanation=reason)
        )
    results.append(
        EvaluationResult(
            name="reply_language",
            value=lang,
            explanation=f"Detected customer reply language: {lang}.",
        )
    )
    return results
