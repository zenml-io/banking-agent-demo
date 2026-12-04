"""Command line interface.

Try the agent:
    dispute-desk ask "GigaMart charged me twice last Tuesday" --customer C-1001
    dispute-desk run-ticket T1-001
    dispute-desk kitaru-check
    dispute-desk search-knowledge "fuel hold release"

Sample tickets and comparisons:
    dispute-desk list-tickets
    dispute-desk validate-tickets
    dispute-desk experiment --name base --profile base --trials 5
    dispute-desk experiment --name swap-resolver --profile base --role-model resolver=compressed
    dispute-desk compare results/base results/compressed
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

from dispute_desk.domain.enums import Role
from dispute_desk.evals.evaluators import EvalResult, evaluate
from dispute_desk.evals.reference import validate_ticket
from dispute_desk.evals.report import render_comparison
from dispute_desk.evals.runner import load_summary, run_experiment
from dispute_desk.knowledge.base import KnowledgeBase
from dispute_desk.llm.models import SettingsModelFactory
from dispute_desk.orchestration.pipeline import DisputeDesk
from dispute_desk.orchestration.records import RunRecord, RunStatus
from dispute_desk.policy.loader import load_policy
from dispute_desk.settings import (
    DEFAULT_CONFIG,
    DEFAULT_KNOWLEDGE,
    DEFAULT_POLICY,
    DEFAULT_SEED,
    DEFAULT_TICKETS,
    MULTI_AGENT_ROLES,
    PROJECT_ROOT,
    Settings,
    load_settings,
)
from dispute_desk.store.bank_store import SeedData
from dispute_desk.tickets import CaseInput, Turn, load_tickets, select_tickets
from dispute_desk.trace_view import TerminalTracer


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", False) else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        return int(args.handler(args))
    except (ValueError, RuntimeError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


# ------------------------------------------------------------------ commands


def _list_tickets(args: argparse.Namespace) -> int:
    for t in load_tickets(args.tickets):
        turns = f"{len(t.turns)} turn{'s' if len(t.turns) > 1 else ''}"
        print(f"{t.id}  tier {t.tier}  {turns:8}  {t.title}  [{', '.join(t.capabilities)}]")
    return 0


def _validate_tickets(args: argparse.Namespace) -> int:
    seed = SeedData.load(args.seed)
    failures = 0
    for ticket in load_tickets(args.tickets):
        result = validate_ticket(ticket, seed)
        print(f"{'ok  ' if result.passed else 'FAIL'} {ticket.id}  {ticket.title}")
        for check in result.failed_checks():
            failures += 1
            print(f"       {check.name}: {check.detail}")
    return 1 if failures else 0


def _ask(args: argparse.Namespace) -> int:
    """Run an ad-hoc customer query and show everything the agent did. No scoring."""
    desk = _build_desk(args)
    case = CaseInput(
        id=f"ASK-{datetime.now():%Y%m%d-%H%M%S}",
        customer_id=args.customer,
        channel=args.channel,
        authenticated=not args.unauthenticated,
        turns=[Turn(message=message) for message in args.messages],
        faults=_parse_faults(args.fault),
    )
    _print_header(desk, case.id, args.mode)
    run = asyncio.run(desk.run(case, mode=args.mode, observer=TerminalTracer(full=args.full)))
    _print_outcome(desk, run)
    return 0 if run.status is RunStatus.COMPLETED else 1


def _run_ticket(args: argparse.Namespace) -> int:
    desk = _build_desk(args)
    ticket = select_tickets(load_tickets(args.tickets), [args.ticket_id], None)[0]
    _print_header(desk, f"{ticket.id}  {ticket.title}", args.mode)
    observer = None if args.quiet else TerminalTracer(full=args.full)
    run = asyncio.run(desk.run(ticket, mode=args.mode, observer=observer))
    _print_outcome(desk, run)
    result = evaluate(ticket, run)
    _print_checks(result)
    return 0 if result.passed else 1


def _kitaru_check(args: argparse.Namespace) -> int:
    from dispute_desk.telemetry.kitaru_adapter import connect

    settings = load_settings(args.config)
    if not settings.kitaru.enabled:
        print("Kitaru recording is off. Set KITARU_ENABLED=true in .env to turn it on.")
        return 1
    connection = connect(settings.kitaru, list(Role))
    print(f"server:  {connection.server_url}")
    for name in sorted(set(connection.agent_names.values())):
        roles = [r for r, n in connection.agent_names.items() if n == name]
        print(f"agent:   {name}  ({connection.agent_ids[roles[0]]})")
        print(f"         records: {', '.join(r.value for r in roles)}")
    url = connection.sessions_url(next(iter(connection.agent_ids)))
    if url:
        print(f"view:    {url}")
    print("ok: runs will be recorded to Kitaru.")
    return 0


def _experiment(args: argparse.Namespace) -> int:
    desk = _build_desk(args)
    tickets = select_tickets(load_tickets(args.tickets), args.ids, args.tier)
    if not tickets:
        raise ValueError("no tickets selected")
    out_dir = args.out / args.name
    total = len(tickets) * args.trials
    done = 0

    def progress(run: RunRecord, result: EvalResult) -> None:
        nonlocal done
        done += 1
        mark = "pass" if result.passed else (result.cause.value if result.cause else "fail")
        print(f"[{done}/{total}] {run.ticket_id} trial {run.trial}: {mark}", flush=True)

    print(f"{args.name}: {len(tickets)} tickets x {args.trials} trials, {args.mode} mode")
    print(f"models: {desk.settings.describe_assignment()}")
    summary, _, _ = asyncio.run(
        run_experiment(
            desk,
            tickets,
            name=args.name,
            trials=args.trials,
            mode=args.mode,
            concurrency=args.concurrency,
            out_dir=out_dir,
            on_result=progress,
        )
    )
    print(f"\npass rate: {summary.pass_rate}")
    print(f"stability: {summary.stability}")
    print(f"report:    {out_dir / 'report.md'}")
    return 0


def _compare(args: argparse.Namespace) -> int:
    report = render_comparison(load_summary(args.baseline), load_summary(args.candidate))
    if args.out:
        args.out.write_text(report, encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(report)
    return 0


def _search_knowledge(args: argparse.Namespace) -> int:
    kb = KnowledgeBase.load(args.knowledge)
    hits = kb.search(args.query, top_k=args.top_k)
    if not hits:
        print("no results")
    for hit in hits:
        status = " (superseded)" if hit.section.superseded else ""
        print(f"{hit.score:7.3f}  {hit.section.id}  {hit.section.title}{status}")
        print(f"         {hit.section.document}")
    return 0


# ------------------------------------------------------------------- helpers


def _build_desk(args: argparse.Namespace) -> DisputeDesk:
    settings = _resolve_settings(args)
    roles = [Role.SINGLE] if args.mode == "single" else list(MULTI_AGENT_ROLES)
    factory = SettingsModelFactory(settings)
    factory.preflight(roles)
    kitaru = None
    if settings.kitaru.enabled and not args.no_kitaru:
        from dispute_desk.telemetry.kitaru_adapter import connect

        kitaru = connect(settings.kitaru, roles)
    return DisputeDesk(
        settings=settings,
        model_factory=factory,
        policy=load_policy(args.policy),
        seed=SeedData.load(args.seed),
        knowledge=KnowledgeBase.load(args.knowledge),
        kitaru=kitaru,
    )


def _parse_faults(items: list[str] | None) -> dict[str, int]:
    faults: dict[str, int] = {}
    for item in items or []:
        tool, _, count = item.partition("=")
        faults[tool] = int(count or 1)
    return faults


def _resolve_settings(args: argparse.Namespace) -> Settings:
    settings = load_settings(args.config)
    overrides: dict[Role, str] = {}
    for item in args.role_model or []:
        role_name, _, profile = item.partition("=")
        if not profile:
            raise ValueError(f"--role-model expects ROLE=PROFILE, got {item!r}")
        overrides[Role(role_name)] = profile
    settings = settings.with_assignment(profile=args.profile, role_overrides=overrides)
    if args.no_gate:
        settings = settings.model_copy(update={"enforce_policy_gate": False})
    return settings


def _print_header(desk: DisputeDesk, title: str, mode: str) -> None:
    print(title)
    roles = [Role.SINGLE] if mode == "single" else list(MULTI_AGENT_ROLES)
    profiles = {desk.settings.roles[r] for r in roles}
    if len(profiles) == 1:
        name = profiles.pop()
        print(f"model: {desk.settings.profiles[name].model} ({name}), {mode} mode")
    else:
        print("models: " + ", ".join(f"{r.value}={desk.settings.roles[r]}" for r in roles))
    if desk.kitaru is not None:
        names = sorted(set(desk.kitaru.agent_names.values()))
        print(f"recording to Kitaru: {desk.kitaru.server_url} (agent {', '.join(names)})")


def _print_outcome(desk: DisputeDesk, run: RunRecord) -> None:
    """What the run ended with: status, actions, replies, usage, where it was recorded."""
    print("\n" + "━" * 72)
    print(f"status: {run.status.value}")
    if run.error_message:
        where = f" in {run.error_role}" if run.error_role else ""
        print(f"error{where}: {run.error_type}: {run.error_message}")
    for index, roles in enumerate(run.role_sequence, start=1):
        print(f"turn {index} path: {' -> '.join(roles) or '(none)'}")

    print("\nactions:")
    for record in run.action_log:
        params = {
            k: v
            for k, v in record.params.items()
            if k not in {"reason", "summary", "evidence_summary"}
        }
        outcome = record.outcome.value
        print(f"  {record.seq}. [{record.role}] {record.action.value} {params} -> {outcome}")
    if not run.action_log:
        print("  (none)")
    print(f"case status: {run.final_case_status}")

    for index, reply in enumerate(run.replies, start=1):
        print(f"\nreply to customer (turn {index}):\n{reply.strip()}")

    u = run.usage
    print(
        f"\nusage: {u.model_requests} model requests, {u.tool_calls} tool calls, "
        f"{u.input_tokens:,} in / {u.output_tokens:,} out tokens, ${u.cost_usd:.4f}, "
        f"{run.wall_time_ms / 1000:.1f}s"
    )
    for role, usage in run.usage_by_role.items():
        print(
            f"  {role:15} {run.assignment.get(role, ''):11} {usage.model_requests:3} req  "
            f"{usage.input_tokens:7,} in  {usage.output_tokens:6,} out  ${usage.cost_usd:.4f}"
        )

    if run.kitaru_sessions and desk.kitaru is not None:
        count = len(run.kitaru_sessions)
        noun = "session" if count == 1 else "sessions"
        print(f"\nKitaru: {count} {noun} recorded, named {run.ticket_id}/...")
        url = desk.kitaru.sessions_url(next(iter(desk.kitaru.agent_ids)))
        if url:
            print(f"  {url}")


def _print_checks(result: EvalResult) -> None:
    print(f"\nticket result: {'PASS' if result.passed else 'FAIL'}")
    if result.cause:
        print(f"cause: {result.cause.value}   suspect role: {result.suspect_role}")
    if result.knowledge is not None:
        k = result.knowledge
        found = ", ".join(k.found) or "none"
        print(f"knowledge required: {', '.join(k.required)}   found: {found}")
    for check in result.checks:
        mark = "ok  " if check.passed else "FAIL"
        print(f"  {mark} {check.name}  {'' if check.passed else check.detail}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dispute-desk", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    def paths(p: argparse.ArgumentParser) -> None:
        p.add_argument("--tickets", type=Path, default=DEFAULT_TICKETS, help="ticket file or dir")
        p.add_argument("--seed", type=Path, default=DEFAULT_SEED)

    def models(p: argparse.ArgumentParser) -> None:
        p.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
        p.add_argument("--policy", type=Path, default=DEFAULT_POLICY)
        p.add_argument("--knowledge", type=Path, default=DEFAULT_KNOWLEDGE, help="knowledge dir")
        p.add_argument("--profile", help="use this model profile for every role")
        p.add_argument(
            "--role-model",
            action="append",
            metavar="ROLE=PROFILE",
            help="override one role's profile (repeatable), applied after --profile",
        )
        p.add_argument("--mode", choices=["multi", "single"], default="multi")
        p.add_argument("--no-gate", action="store_true", help="disable the policy gate")
        p.add_argument("--no-kitaru", action="store_true", help="do not record to Kitaru")
        p.add_argument("-v", "--verbose", action="store_true", help="debug logging")

    def trace(p: argparse.ArgumentParser) -> None:
        p.add_argument("--full", action="store_true", help="print tool results in full")

    p = sub.add_parser("list-tickets", help="list the tickets")
    paths(p)
    p.set_defaults(handler=_list_tickets)

    p = sub.add_parser("validate-tickets", help="run every ticket's reference solution")
    paths(p)
    p.set_defaults(handler=_validate_tickets)

    p = sub.add_parser("ask", help="run your own customer message and watch the agent work")
    p.add_argument("messages", nargs="+", help="customer message; several = follow-up turns")
    p.add_argument("--customer", help="customer id on the case, e.g. C-1001")
    p.add_argument("--channel", default="app_chat")
    p.add_argument("--unauthenticated", action="store_true", help="mark the channel unverified")
    p.add_argument("--fault", action="append", metavar="TOOL=N", help="fail a tool's first N calls")
    p.add_argument("--seed", type=Path, default=DEFAULT_SEED)
    models(p)
    trace(p)
    p.set_defaults(handler=_ask)

    p = sub.add_parser("run-ticket", help="run one sample ticket, watch it, and check the result")
    p.add_argument("ticket_id")
    p.add_argument("--quiet", action="store_true", help="do not print the live trace")
    paths(p)
    models(p)
    trace(p)
    p.set_defaults(handler=_run_ticket)

    p = sub.add_parser("kitaru-check", help="verify the Kitaru server and agent are reachable")
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    p.set_defaults(handler=_kitaru_check)

    p = sub.add_parser("experiment", help="run tickets x trials and write results")
    p.add_argument("--name", required=True, help="experiment name (results subdirectory)")
    p.add_argument("--trials", type=int, default=5)
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--ids", nargs="*", help="only these ticket ids")
    p.add_argument("--tier", nargs="*", type=int, choices=[1, 2, 3], help="only these tiers")
    p.add_argument("--out", type=Path, default=PROJECT_ROOT / "results")
    paths(p)
    models(p)
    p.set_defaults(handler=_experiment)

    p = sub.add_parser("search-knowledge", help="see what the retriever returns for a query")
    p.add_argument("query")
    p.add_argument("--top-k", type=int, default=3)
    p.add_argument("--knowledge", type=Path, default=DEFAULT_KNOWLEDGE)
    p.set_defaults(handler=_search_knowledge)

    p = sub.add_parser("compare", help="compare two experiment result directories")
    p.add_argument("baseline", type=Path)
    p.add_argument("candidate", type=Path)
    p.add_argument("--out", type=Path, help="write the Markdown report here")
    p.set_defaults(handler=_compare)
    return parser


if __name__ == "__main__":
    raise SystemExit(main())
