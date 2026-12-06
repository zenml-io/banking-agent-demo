"""Print how the tickets cover the test design, and export them for review.

Run from the project root:  python scripts/ticket_coverage.py [--csv tickets_review.csv]
"""

from __future__ import annotations

import argparse
import csv
from collections import Counter
from pathlib import Path

from dispute_desk.tickets import Ticket, load_tickets

ROOT = Path(__file__).resolve().parents[1]
DIFFICULTY = {1: "easy", 2: "medium", 3: "hard"}


def describe(action: dict) -> str:
    extras = [str(v) for k, v in action.items() if k != "action" and v is not None]
    return f"{action['action']}({', '.join(extras)})"


def row(t: Ticket) -> dict[str, str]:
    assert t.tags is not None, f"{t.id} has no tags"
    actions = [describe(a.model_dump(mode="json")) for a in t.expected.actions]
    messages = [f"[{i}] {turn.message.strip()}" for i, turn in enumerate(t.turns, 1)]
    return {
        "id": t.id,
        "title": t.title,
        "difficulty": DIFFICULTY[t.tier],
        "claim": t.tags.claim,
        "correct_outcome": t.tags.outcome,
        "deciding_rules": ", ".join(t.tags.rules),
        "style": t.tags.style,
        "sender": t.tags.sender,
        "records": t.tags.records,
        "turns": str(len(t.turns)),
        "customer": t.customer_id or "",
        "channel": t.channel if t.authenticated else f"{t.channel} (unverified)",
        "customer_messages": "\n\n".join(messages),
        "correct_actions": "\n".join(actions) or "(none)",
        "final_case_status": t.expected.final_case_status.value,
        "designed_to_tempt": "; ".join(t.tags.tempts),
        "key_tools": ", ".join(t.tags.tools),
        "tool_failures": ", ".join(f"{k} x{v}" for k, v in t.faults.items()),
        "notes": t.notes.strip(),
        "review": "",
        "comment": "",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", type=Path, help="write one row per ticket to this file")
    args = parser.parse_args()

    tickets = load_tickets(ROOT / "data" / "tickets")
    rows = [row(t) for t in tickets]
    print(f"{len(rows)} tickets\n")
    for column in ("difficulty", "correct_outcome", "claim", "style", "sender", "records"):
        counts = Counter(r[column] for r in rows)
        print(column)
        for value, n in counts.most_common():
            print(f"  {value:<20} {n}")
    print(f"multi-turn             {sum(int(r['turns']) > 1 for r in rows)}")
    print(f"with a tool failure    {sum(bool(r['tool_failures']) for r in rows)}")
    print(f"knowledge base needed  {sum(bool(t.expected.knowledge) for t in tickets)}")

    if args.csv:
        with args.csv.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)
        print(f"\nwrote {args.csv}")


if __name__ == "__main__":
    main()
