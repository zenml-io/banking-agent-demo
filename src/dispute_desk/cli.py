"""Command line interface.

Try the agent:
    dispute-desk ask "GigaMart charged me twice last Tuesday" --customer C-1001
    dispute-desk ask "..." --customer C-1001 --profile compressed
    dispute-desk run-ticket T1-001
    dispute-desk kitaru-check
    dispute-desk search-knowledge "fuel hold release"

Run the tickets and keep everything (no scoring):
    dispute-desk list-tickets
    dispute-desk validate-tickets
    dispute-desk run-tickets --name base-v1 --profile base --trials 3
    dispute-desk run-tickets --name compressed-v1 --profile compressed --trials 3
    dispute-desk compare results/base-v1 results/compressed-v1     # usage side by side

Compare models inside Kitaru (see the README, "Experiments in Kitaru"):
    dispute-desk kitaru-check
    dispute-desk kitaru-evaluator --out build/dispute_desk_checks.py
    dispute-desk kitaru-run            # started by a Kitaru worker, not by hand

Score saved runs later, without calling the model again:
    dispute-desk score results/base-v1
    dispute-desk score results/compressed-v1
    dispute-desk compare results/base-v1 results/compressed-v1     # now with quality
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import sys
from datetime import datetime
from pathlib import Path

from dispute_desk.evals.evaluators import EvalResult, evaluate
from dispute_desk.evals.reference import validate_ticket
from dispute_desk.evals.report import render_comparison
from dispute_desk.evals.runner import (
    collect,
    load_summary,
    render_usage_comparison,
    save_run,
    score,
)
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
    PROJECT_ROOT,
    load_settings,
)
from dispute_desk.store.bank_store import SeedData
from dispute_desk.tickets import CaseInput, Ticket, Turn, load_tickets, select_tickets
from dispute_desk.trace_view import TerminalTracer

_FREE_TEXT = {"reason", "summary", "evidence_summary"}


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


def _ask(args: argparse.Namespace) -> int:
    """Run an ad-hoc customer message and show everything the agent did. No scoring."""
    desk = _build_desk(args)
    case = CaseInput(
        id=f"ASK-{datetime.now():%Y%m%d-%H%M%S}",
        customer_id=args.customer,
        channel=args.channel,
        authenticated=not args.unauthenticated,
        turns=[Turn(message=message) for message in args.messages],
        faults=_parse_faults(args.fault),
    )
    _print_header(desk, case.id)
    run = asyncio.run(desk.run(case, observer=TerminalTracer(full=args.full)))
    _print_outcome(desk, run)
    _save_single(args, desk, run, "ask")
    return 0 if run.status is RunStatus.COMPLETED else 1


def _run_ticket(args: argparse.Namespace) -> int:
    desk = _build_desk(args)
    ticket = select_tickets(load_tickets(args.tickets), [args.ticket_id], None)[0]
    _print_header(desk, f"{ticket.id}  {ticket.title}")
    observer = None if args.quiet else TerminalTracer(full=args.full)
    run = asyncio.run(desk.run(ticket, observer=observer))
    _print_outcome(desk, run, show_replies=args.quiet)
    _save_single(args, desk, run, "tickets")
    if args.check:
        result = evaluate(ticket, run)
        _print_checks(result)
        return 0 if result.passed else 1
    return 0 if run.status is RunStatus.COMPLETED else 1


def _save_single(args: argparse.Namespace, desk: DisputeDesk, run: RunRecord, kind: str) -> None:
    if args.no_save:
        return
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = run.ticket_id if run.ticket_id.startswith("ASK-") else f"{run.ticket_id}-{stamp}"
    out_dir = args.out / kind / f"{name}-{desk.settings.profile}"
    save_run(out_dir, desk, run)
    print(f"saved: {out_dir}")


def _experiment(args: argparse.Namespace) -> int:
    """Run the tickets and save everything. Scoring is a separate step (`score`)."""
    desk = _build_desk(args)
    tickets = select_tickets(load_tickets(args.tickets), args.ids, args.tier)
    if not tickets:
        raise ValueError("no tickets selected")
    out_dir = args.out / args.name
    total = len(tickets) * args.trials
    done = 0

    def progress(run: RunRecord) -> None:
        nonlocal done
        done += 1
        u = run.usage
        print(
            f"[{done}/{total}] {run.ticket_id} trial {run.trial}: {run.status.value}, "
            f"{u.model_requests} requests, {u.tool_calls} tool calls, "
            f"{u.input_tokens:,} in / {u.output_tokens:,} out, ${u.cost_usd:.4f}, "
            f"{run.wall_time_ms / 1000:.1f}s",
            flush=True,
        )

    _print_header(desk, f"{args.name}: {len(tickets)} tickets x {args.trials} trials")
    runs = asyncio.run(
        collect(
            desk,
            tickets,
            trials=args.trials,
            concurrency=args.concurrency,
            out_dir=out_dir,
            on_run=progress,
        )
    )
    completed = sum(1 for r in runs if r.status is RunStatus.COMPLETED)
    cost = sum(r.usage.cost_usd for r in runs)
    print(f"\n{completed} of {len(runs)} runs completed, total cost ${cost:.4f}")
    print(f"saved:  {out_dir}")
    print(f"usage:  {out_dir / 'usage.md'}")
    if desk.kitaru is not None:
        _write_session_list(desk, runs, out_dir, args.name)
    print(f"Nothing was scored. To score these runs later: dispute-desk score {out_dir}")
    return 0 if completed == len(runs) else 1


def _write_session_list(desk: DisputeDesk, runs: list[RunRecord], out_dir: Path, name: str) -> None:
    """Save the ids of the sessions just recorded, ready to freeze as a Kitaru cohort."""
    from dispute_desk.telemetry.kitaru_adapter import find_session_ids

    assert desk.kitaru is not None
    names = [session for run in runs for session in run.kitaru_sessions]
    ids = find_session_ids(desk.kitaru, names)
    path = out_dir / "kitaru_sessions.txt"
    path.write_text("".join(f"{ids[n]}\n" for n in names if n in ids), encoding="utf-8")
    print(f"Kitaru: {len(ids)} of {len(names)} sessions recorded; ids in {path}")
    print("To freeze them as the baseline cohort:")
    print(f"  kitaru cohort create {name} --agent {desk.kitaru.agent_name} --sessions-file {path}")


def _score(args: argparse.Namespace) -> int:
    summary, _ = score(args.results, load_tickets(args.tickets))
    print(f"pass rate: {summary.pass_rate}")
    print(f"stability: {summary.stability}")
    print(f"report:    {args.results / 'report.md'}")
    return 0


def _compare(args: argparse.Namespace) -> int:
    scored = all((d / "summary.json").exists() for d in (args.baseline, args.candidate))
    if scored:
        report = render_comparison(load_summary(args.baseline), load_summary(args.candidate))
    else:
        report = render_usage_comparison(args.baseline, args.candidate)
    if args.out:
        args.out.write_text(report, encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(report)
    return 0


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


def _search_knowledge(args: argparse.Namespace) -> int:
    hits = KnowledgeBase.load(args.knowledge).search(args.query, top_k=args.top_k)
    if not hits:
        print("no results")
    for hit in hits:
        status = " (superseded)" if hit.section.superseded else ""
        print(f"{hit.score:7.3f}  {hit.section.id}  {hit.section.title}{status}")
        print(f"         {hit.section.document}")
    return 0


def _kitaru_check(args: argparse.Namespace) -> int:
    from dispute_desk.telemetry.kitaru_adapter import connect

    settings = load_settings(args.config)
    if not settings.kitaru.enabled:
        print("Kitaru recording is off. Set KITARU_ENABLED=true in .env to turn it on.")
        return 1
    connection = connect(settings.kitaru)
    print(f"server:  {connection.server_url}")
    print(f"agent:   {connection.agent_name}  ({connection.agent_id})")
    print(f"version: {connection.agent_version}  ({connection.agent_version_id})")
    print(f"command: {connection.run_command or '(none)'}")
    url = connection.sessions_url()
    if url:
        print(f"view:    {url}")
    print("ok: runs will be recorded to Kitaru against that version.")
    if "kitaru-run" not in (connection.run_command or ""):
        print(
            "\nwarning: this version cannot be replayed, so it cannot be used in an experiment.\n"
            "A Kitaru worker replays a session by starting the version's command, which has\n"
            'to be "dispute-desk kitaru-run". Register a new version before recording a baseline:\n'
            f"  kitaru agent version register {connection.agent_name} "
            '--command "dispute-desk kitaru-run" --working-dir "$(pwd)"'
        )
        return 1
    return 0


def _kitaru_evaluator(args: argparse.Namespace) -> int:
    """Write the Kitaru evaluator script with the tickets' expectations embedded."""
    from dispute_desk.evals.kitaru_export import render_evaluator

    tickets = load_tickets(args.tickets)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(render_evaluator(tickets), encoding="utf-8")
    print(f"wrote {args.out} ({len(tickets)} tickets)")
    print("First time:")
    print(f"  kitaru evaluator register dispute-desk-checks --script {args.out}")
    print("After the tickets change:")
    print(f"  kitaru evaluator version register dispute-desk-checks --script {args.out}")
    return 0


_CONTEXT_FIELDS = {
    "case": r"Case id: CASE-(\S+)",
    "turn": r"Turn: (\d+)",
    "channel": r"Channel: (\S+)",
    "authenticated": r"Authenticated: (true|false)",
    "customer": r"Customer id on the case: (.+)",
}


def case_from_inputs(inputs: object, tickets: list[Ticket]) -> tuple[CaseInput, int]:
    """Rebuild the case a recorded session belonged to, and which turn it was.

    A session's input is the turn prompt the desk wrote: a case context block and
    the customer's message. A ticket is found by its id; a free ``ask`` case is
    rebuilt from the context itself.
    """
    text = inputs if isinstance(inputs, str) else json.dumps(inputs, default=str)
    found = {name: re.search(pattern, text) for name, pattern in _CONTEXT_FIELDS.items()}
    if found["case"] is None or found["turn"] is None:
        raise ValueError(
            "the session input is not a dispute-desk turn prompt (no 'Case id' / 'Turn')"
        )
    case_id, turn = found["case"].group(1), int(found["turn"].group(1))
    for ticket in tickets:
        if ticket.id == case_id:
            if turn > len(ticket.turns):
                raise ValueError(f"{case_id} has {len(ticket.turns)} turns, not {turn}")
            return ticket, turn
    if turn != 1:
        raise ValueError(
            f"{case_id} is not a ticket, and only the first message of a free case can be replayed"
        )
    message = re.search(r"<customer_message>\n(.*?)\n</customer_message>", text, re.DOTALL)
    if message is None:
        raise ValueError("the session input has no <customer_message> block")
    customer = found["customer"].group(1).strip() if found["customer"] else ""
    case = CaseInput(
        id=case_id,
        customer_id=None if customer.startswith("(") or not customer else customer,
        channel=found["channel"].group(1) if found["channel"] else "app_chat",
        authenticated=bool(found["authenticated"] and found["authenticated"].group(1) == "true"),
        turns=[Turn(message=message.group(1))],
    )
    return case, 1


OVERRIDE_PREFIX = "openai-chat:"


def _kitaru_run(args: argparse.Namespace) -> int:
    """Re-run one recorded session. Started by a Kitaru worker for a replay.

    The worker passes the baseline session's input; this rebuilds the case from it,
    re-runs any earlier customer messages unrecorded to restore the state of the
    case, and records the replayed message as a new session. A model override on
    the replay selects the profile configured for that model.
    """
    from kitaru.task import get_task_id, get_task_inputs

    from dispute_desk.telemetry.kitaru_adapter import replay_model_override, task_connection

    if not get_task_id():
        raise ValueError(
            "kitaru-run is the command a Kitaru worker starts to replay a session; it is "
            "not run by hand. Start a worker with `kitaru worker start` and create a replay "
            "or an experiment run."
        )
    settings = load_settings(args.config)
    case, turn = case_from_inputs(get_task_inputs(), load_tickets(args.tickets))
    profile = args.profile
    override = replay_model_override()
    if override is not None:
        if not override.startswith(OVERRIDE_PREFIX):
            name = override.rsplit(":", 1)[-1]
            raise ValueError(
                f"model override '{override}' cannot be used: write it as "
                f"'{OVERRIDE_PREFIX}{name}' so it is called through the chat completions API."
            )
        profile = settings.profile_for_model(override)
        if profile is None:
            raise ValueError(
                f"the replay asks for model '{override}', but no profile in {args.config} "
                "runs it. Add a profile with its endpoint and prices, then replay again."
            )
    elif getattr(args, "routed", False):
        from dispute_desk.orchestration.router import select_routed_profile

        profile, route_reason = select_routed_profile(case)
        print(f"router: {case.id} -> {profile} ({route_reason})")
    settings = settings.with_profile(profile)
    factory = SettingsModelFactory(settings)
    factory.preflight()
    # Kitaru applies a model override by building the named model through PydanticAI,
    # which reads the OpenAI-compatible endpoint from these two variables. Overwrite
    # any pre-existing OPENAI_* values from .env (such as an OpenAI judge key) so the
    # replay authenticates against the selected profile's endpoint.
    os.environ["OPENAI_BASE_URL"] = settings.active.base_url()
    os.environ["OPENAI_API_KEY"] = settings.active.api_key()

    desk = DisputeDesk(
        settings=settings,
        model_factory=factory,
        policy=load_policy(args.policy),
        seed=SeedData.load(args.seed),
        knowledge=KnowledgeBase.load(args.knowledge),
        kitaru=task_connection(),
    )
    name = os.environ.get("KITARU_SESSION_NAME") or f"{case.id}/{settings.profile}/replay/t{turn}"
    run = asyncio.run(desk.run(case, upto_turn=turn, record_turns={turn}, session_name=name))
    u = run.usage
    print(
        f"{case.id} turn {turn} on {settings.active.model}: {run.status.value}, "
        f"{u.model_requests} model requests, {u.tool_calls} tool calls"
    )
    if run.error_message:
        print(f"error: {run.error_type}: {run.error_message}", file=sys.stderr)
    # A model that fails the ticket is a result, and is recorded as a failed session.
    # Only a problem with the endpoint, the recording or this program fails the replay.
    return 0 if run.status in (RunStatus.COMPLETED, RunStatus.MODEL_ERROR) else 1


# ------------------------------------------------------------------- helpers


def _build_desk(args: argparse.Namespace) -> DisputeDesk:
    settings = load_settings(args.config).with_profile(args.profile)
    factory = SettingsModelFactory(settings)
    factory.preflight()
    kitaru = None
    if settings.kitaru.enabled and not args.no_kitaru:
        from dispute_desk.telemetry.kitaru_adapter import connect

        kitaru = connect(settings.kitaru)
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


def _print_header(desk: DisputeDesk, title: str) -> None:
    print(title)
    print(f"model: {desk.settings.active.model} (profile {desk.settings.profile})")
    if desk.kitaru is not None:
        print(f"recording to Kitaru: {desk.kitaru.server_url} (agent {desk.kitaru.agent_name})")


def _print_outcome(desk: DisputeDesk, run: RunRecord, *, show_replies: bool = False) -> None:
    """What the run ended with: status, actions, usage, where it was recorded."""
    print("\n" + "━" * 72)
    print(f"status: {run.status.value}")
    if run.error_message:
        print(f"error: {run.error_type}: {run.error_message}")

    print("actions:")
    for record in run.action_log:
        params = ", ".join(f"{k}={v}" for k, v in record.params.items() if k not in _FREE_TEXT)
        print(f"  {record.seq}. {record.action.value}({params}) -> {record.outcome.value}")
    if not run.action_log:
        print("  (none)")
    print(f"case status: {run.final_case_status}")

    if show_replies:
        for index, reply in enumerate(run.replies, start=1):
            print(f"\nreply to customer (turn {index}):\n{reply.strip()}")

    u = run.usage
    print(
        f"\nusage: {u.model_requests} model requests, {u.tool_calls} tool calls, "
        f"{u.input_tokens:,} in / {u.output_tokens:,} out tokens, ${u.cost_usd:.4f}, "
        f"{run.wall_time_ms / 1000:.1f}s"
    )
    if run.kitaru_sessions and desk.kitaru is not None:
        count = len(run.kitaru_sessions)
        noun = "session" if count == 1 else "sessions"
        print(f"Kitaru: {count} {noun} recorded: {', '.join(run.kitaru_sessions)}")
        url = desk.kitaru.sessions_url()
        if url:
            print(f"  {url}")


def _print_checks(result: EvalResult) -> None:
    print(f"\nticket result: {'PASS' if result.passed else 'FAIL'}")
    if result.cause:
        print(f"cause (first guess): {result.cause.value}")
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

    def data(p: argparse.ArgumentParser, *, tickets: bool = True) -> None:
        if tickets:
            p.add_argument("--tickets", type=Path, default=DEFAULT_TICKETS, help="file or dir")
        p.add_argument("--seed", type=Path, default=DEFAULT_SEED)

    def agent(p: argparse.ArgumentParser) -> None:
        p.add_argument("--profile", help="model profile to run on, e.g. base or compressed")
        p.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
        p.add_argument("--policy", type=Path, default=DEFAULT_POLICY)
        p.add_argument("--knowledge", type=Path, default=DEFAULT_KNOWLEDGE, help="knowledge dir")
        p.add_argument("--no-kitaru", action="store_true", help="do not record to Kitaru")
        p.add_argument("-v", "--verbose", action="store_true", help="debug logging")

    p = sub.add_parser("ask", help="send your own customer message and watch the agent work")
    p.add_argument("messages", nargs="+", help="customer message; several = follow-up turns")
    p.add_argument("--customer", help="customer id on the case, e.g. C-1001")
    p.add_argument("--channel", default="app_chat")
    p.add_argument("--unauthenticated", action="store_true", help="mark the channel unverified")
    p.add_argument("--fault", action="append", metavar="TOOL=N", help="fail a tool's first N calls")
    p.add_argument("--full", action="store_true", help="print tool results in full")
    p.add_argument("--out", type=Path, default=PROJECT_ROOT / "results")
    p.add_argument("--no-save", action="store_true", help="do not write the run to disk")
    data(p, tickets=False)
    agent(p)
    p.set_defaults(handler=_ask)

    p = sub.add_parser("run-ticket", help="run one ticket, watch it, and save the run")
    p.add_argument("ticket_id")
    p.add_argument("--quiet", action="store_true", help="do not print the live trace")
    p.add_argument("--check", action="store_true", help="also score the run against the ticket")
    p.add_argument("--full", action="store_true", help="print tool results in full")
    p.add_argument("--out", type=Path, default=PROJECT_ROOT / "results")
    p.add_argument("--no-save", action="store_true", help="do not write the run to disk")
    data(p)
    agent(p)
    p.set_defaults(handler=_run_ticket)

    p = sub.add_parser(
        "run-tickets",
        aliases=["experiment"],  # the old name; kept so existing commands still work
        help="run tickets x trials, save everything, record to Kitaru if enabled (no scoring)",
    )
    p.add_argument("--name", required=True, help="experiment name (results subdirectory)")
    p.add_argument("--trials", type=int, default=3)
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--ids", nargs="*", help="only these ticket ids")
    p.add_argument("--tier", nargs="*", type=int, choices=[1, 2, 3], help="only these tiers")
    p.add_argument("--out", type=Path, default=PROJECT_ROOT / "results")
    data(p)
    agent(p)
    p.set_defaults(handler=_experiment)

    p = sub.add_parser("score", help="score saved runs against the tickets' expectations")
    p.add_argument("results", type=Path, help="an experiment directory, e.g. results/base-v1")
    p.add_argument("--tickets", type=Path, default=DEFAULT_TICKETS, help="file or dir")
    p.set_defaults(handler=_score)

    p = sub.add_parser(
        "compare", help="compare two experiment directories (usage, or quality once scored)"
    )
    p.add_argument("baseline", type=Path)
    p.add_argument("candidate", type=Path)
    p.add_argument("--out", type=Path, help="write the Markdown report here")
    p.set_defaults(handler=_compare)

    p = sub.add_parser("list-tickets", help="list the sample tickets")
    data(p)
    p.set_defaults(handler=_list_tickets)

    p = sub.add_parser("validate-tickets", help="run every ticket's reference solution")
    data(p)
    p.set_defaults(handler=_validate_tickets)

    p = sub.add_parser("search-knowledge", help="see what the retriever returns for a query")
    p.add_argument("query")
    p.add_argument("--top-k", type=int, default=3)
    p.add_argument("--knowledge", type=Path, default=DEFAULT_KNOWLEDGE)
    p.set_defaults(handler=_search_knowledge)

    p = sub.add_parser(
        "kitaru-run", help="replay one recorded session (started by a Kitaru worker)"
    )
    data(p)
    agent(p)
    p.add_argument(
        "--routed",
        action="store_true",
        help="select base vs compressed model per ticket using arrival-time routing rules",
    )
    p.set_defaults(handler=_kitaru_run)

    p = sub.add_parser("kitaru-evaluator", help="write the Kitaru evaluator script for the tickets")
    p.add_argument("--tickets", type=Path, default=DEFAULT_TICKETS, help="file or dir")
    p.add_argument("--out", type=Path, default=PROJECT_ROOT / "build" / "dispute_desk_checks.py")
    p.set_defaults(handler=_kitaru_evaluator)

    p = sub.add_parser("kitaru-check", help="verify the Kitaru server, agent and version")
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    p.set_defaults(handler=_kitaru_check)
    return parser


if __name__ == "__main__":
    raise SystemExit(main())
