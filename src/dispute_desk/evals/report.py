"""Markdown reports: one experiment, or two side by side."""

from __future__ import annotations

from decimal import Decimal

from dispute_desk.evals.evaluators import EvalResult
from dispute_desk.evals.summary import ExperimentSummary, Rate, Stability


def _usd(value: Decimal | None, places: int = 4) -> str:
    return "n/a" if value is None else f"${value:.{places}f}"


def _num(value: float | None, fmt: str = ",.0f") -> str:
    return "n/a" if value is None else format(value, fmt)


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def _table(headers: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join(out)


def _assignment(summary: ExperimentSummary) -> str:
    profiles = set(summary.assignment.values())
    if len(profiles) == 1:
        return f"all roles on `{profiles.pop()}`"
    return ", ".join(f"{role}=`{profile}`" for role, profile in summary.assignment.items())


def render_report(summary: ExperimentSummary, evals: list[EvalResult]) -> str:
    s = summary
    excluded = sum(s.runs_excluded.values())
    lines = [
        f"# Experiment: {s.name}",
        "",
        f"- **Mode:** {s.mode}; {_assignment(s)}",
        f"- **Size:** {s.tickets} tickets x {s.trials} trials = {s.runs_total} runs "
        f"({s.runs_scored} scored, {excluded} excluded for infrastructure failures)",
        "",
        "## Headline",
        "",
        _table(
            ["Metric", "Value"],
            [
                ["Pass rate (scored runs)", str(s.pass_rate)],
                [
                    "Tickets passing every trial",
                    f"{s.stability[Stability.STABLE_PASS.value]}/{s.tickets}",
                ],
                [
                    "Tickets that flipped between trials",
                    f"{s.stability[Stability.FLAKY.value]} ({_pct(s.flip_rate)})",
                ],
                ["Runs with a serious error", str(s.serious_error_runs)],
                ["Cost per successful ticket", _usd(s.cost_per_successful_ticket_usd)],
                ["Tokens per successful ticket", _num(s.tokens_per_successful_ticket)],
                [
                    "End-to-end time p50 / p95",
                    f"{s.wall_time_ms.p50 / 1000:.1f}s / {s.wall_time_ms.p95 / 1000:.1f}s",
                ],
                ["Model requests per run (mean)", _num(s.mean_model_requests_per_run, ".1f")],
            ],
        ),
        "",
        "Cost and tokens per successful ticket include the spend on failed runs.",
        "",
        "## Pass rate by tier and capability",
        "",
        _table(
            ["Slice", "Pass rate"],
            [[k, str(v)] for k, v in {**s.pass_rate_by_tier, **s.pass_rate_by_capability}.items()],
        ),
        "",
        "## Failures",
        "",
    ]
    if s.failures_by_cause:
        lines += [
            _table(
                ["Cause", "Runs"], [[k, str(v)] for k, v in sorted(s.failures_by_cause.items())]
            ),
            "",
            _table(
                ["Suspect role", "Runs"],
                [[k, str(v)] for k, v in sorted(s.failures_by_suspect_role.items())],
            ),
            "",
            "Causes and suspect roles are heuristic first-pass labels. Confirm against the trace.",
            "",
        ]
    else:
        lines += ["No scored run failed.", ""]
    if s.runs_excluded:
        lines += [
            "Excluded runs: "
            + ", ".join(f"{k}: {v}" for k, v in s.runs_excluded.items())
            + ". Fix and re-run these; they say nothing about model quality.",
            "",
        ]

    if s.knowledge is not None:
        k = s.knowledge
        lines += [
            "## Retrieval",
            "",
            f"{k.runs} scored runs were on tickets whose answer depends on the knowledge base.",
            "",
            _table(
                ["Metric", "Value"],
                [
                    ["Runs that surfaced every required section", f"{k.fully_retrieved}/{k.runs}"],
                    ["Mean recall of required sections", _pct(k.mean_recall)],
                    ["Runs that never searched", str(k.never_searched)],
                    ["Lookups per run (mean)", _num(k.mean_lookups_per_run, ".1f")],
                    ["Pass rate when the section was found", str(k.pass_rate_when_retrieved)],
                    ["Pass rate when it was not", str(k.pass_rate_when_missed)],
                ],
            ),
            "",
            "A low pass rate *with* the section found means the model retrieved the right "
            "text and misused it (for example, followed a superseded section).",
            "",
        ]

    lines += [
        "## Usage by role",
        "",
        _table(
            ["Role", "Profile", "Requests", "Input tokens", "Output tokens", "Cost", "Model time"],
            [
                [
                    role,
                    u.profile,
                    str(u.model_requests),
                    f"{u.input_tokens:,}",
                    f"{u.output_tokens:,}",
                    _usd(u.cost_usd),
                    f"{u.model_latency_ms / 1000:.1f}s",
                ]
                for role, u in s.usage_by_role.items()
            ],
        ),
        "",
        "## Per ticket",
        "",
        _table(
            ["Ticket", "Tier", "Passes", "Stability", "Failure causes"],
            [
                [
                    t.ticket_id,
                    str(t.tier),
                    f"{t.passes}/{t.scored_trials}",
                    t.stability.value,
                    ", ".join(f"{k} x{v}" for k, v in t.causes.items()) or "-",
                ]
                for t in s.per_ticket
            ],
        ),
        "",
    ]

    failed = [e for e in evals if e.scored and not e.passed]
    if failed:
        lines += ["## Failed runs", ""]
        for e in failed:
            flag = " **[serious]**" if e.serious_error else ""
            cause = e.cause.value if e.cause else "unknown"
            lines.append(
                f"- `{e.ticket_id}` trial {e.trial} (run `{e.run_id}`): "
                f"{cause}, suspect {e.suspect_role or 'n/a'}{flag}"
            )
            lines += [f"  - {c.name}: {c.detail}" for c in e.failed_checks()]
        lines.append("")
    return "\n".join(lines)


def render_comparison(a: ExperimentSummary, b: ExperimentSummary) -> str:
    """Compare experiment ``b`` (candidate) against ``a`` (baseline)."""

    def ratio(x: Decimal | float | None, y: Decimal | float | None) -> str:
        if x is None or y is None or not x:
            return "n/a"
        return f"{float(y) / float(x) - 1:+.0%}"

    def rate(r: Rate) -> str:
        return str(r)

    rows = [
        ["Pass rate", rate(a.pass_rate), rate(b.pass_rate), _points(a.pass_rate, b.pass_rate)],
        [
            "Tickets passing every trial",
            str(a.stability[Stability.STABLE_PASS.value]),
            str(b.stability[Stability.STABLE_PASS.value]),
            "",
        ],
        ["Flip rate", _pct(a.flip_rate), _pct(b.flip_rate), ""],
        ["Runs with a serious error", str(a.serious_error_runs), str(b.serious_error_runs), ""],
        [
            "Cost per successful ticket",
            _usd(a.cost_per_successful_ticket_usd),
            _usd(b.cost_per_successful_ticket_usd),
            ratio(a.cost_per_successful_ticket_usd, b.cost_per_successful_ticket_usd),
        ],
        [
            "Tokens per successful ticket",
            _num(a.tokens_per_successful_ticket),
            _num(b.tokens_per_successful_ticket),
            ratio(a.tokens_per_successful_ticket, b.tokens_per_successful_ticket),
        ],
        [
            "Output tokens per run (mean)",
            _num(a.mean_output_tokens_per_run),
            _num(b.mean_output_tokens_per_run),
            ratio(a.mean_output_tokens_per_run, b.mean_output_tokens_per_run),
        ],
        [
            "End-to-end time p50",
            f"{a.wall_time_ms.p50 / 1000:.1f}s",
            f"{b.wall_time_ms.p50 / 1000:.1f}s",
            ratio(a.wall_time_ms.p50, b.wall_time_ms.p50),
        ],
        [
            "End-to-end time p95",
            f"{a.wall_time_ms.p95 / 1000:.1f}s",
            f"{b.wall_time_ms.p95 / 1000:.1f}s",
            ratio(a.wall_time_ms.p95, b.wall_time_ms.p95),
        ],
    ]

    if a.knowledge is not None and b.knowledge is not None:
        ka, kb = a.knowledge, b.knowledge
        rows += [
            [
                "Retrieval: runs with every required section",
                f"{ka.fully_retrieved}/{ka.runs}",
                f"{kb.fully_retrieved}/{kb.runs}",
                "",
            ],
            [
                "Retrieval: runs that never searched",
                str(ka.never_searched),
                str(kb.never_searched),
                "",
            ],
            [
                "Retrieval: pass rate when section found",
                rate(ka.pass_rate_when_retrieved),
                rate(kb.pass_rate_when_retrieved),
                _points(ka.pass_rate_when_retrieved, kb.pass_rate_when_retrieved),
            ],
        ]

    lines = [
        f"# Comparison: {a.name} (baseline) vs {b.name} (candidate)",
        "",
        f"- **Baseline:** {_assignment(a)}; {a.tickets} tickets x {a.trials} trials",
        f"- **Candidate:** {_assignment(b)}; {b.tickets} tickets x {b.trials} trials",
        "",
        "## Headline",
        "",
        _table(["Metric", a.name, b.name, "Change"], rows),
        "",
        "## Pass rate by slice",
        "",
    ]
    slices_a = {**a.pass_rate_by_tier, **a.pass_rate_by_capability}
    slices_b = {**b.pass_rate_by_tier, **b.pass_rate_by_capability}
    lines += [
        _table(
            ["Slice", a.name, b.name, "Change"],
            [
                [k, rate(slices_a[k]), rate(slices_b[k]), _points(slices_a[k], slices_b[k])]
                for k in slices_a
                if k in slices_b
            ],
        ),
        "",
        "## Failure causes",
        "",
        _table(
            ["Cause", a.name, b.name],
            [
                [c, str(a.failures_by_cause.get(c, 0)), str(b.failures_by_cause.get(c, 0))]
                for c in sorted(set(a.failures_by_cause) | set(b.failures_by_cause))
            ]
            or [["(none)", "0", "0"]],
        ),
        "",
        "## Tickets whose stability changed",
        "",
    ]
    by_id_b = {t.ticket_id: t for t in b.per_ticket}
    changed = [
        [
            t.ticket_id,
            str(t.tier),
            f"{t.stability.value} ({t.passes}/{t.scored_trials})",
            f"{by_id_b[t.ticket_id].stability.value} "
            f"({by_id_b[t.ticket_id].passes}/{by_id_b[t.ticket_id].scored_trials})",
        ]
        for t in a.per_ticket
        if t.ticket_id in by_id_b and by_id_b[t.ticket_id].stability is not t.stability
    ]
    lines += [
        _table(["Ticket", "Tier", a.name, b.name], changed) if changed else "None.",
        "",
        "A ticket that is flaky in the baseline sets the noise floor: a candidate "
        "difference smaller than the baseline's own run-to-run variation is not evidence "
        "of a model difference.",
        "",
    ]
    return "\n".join(lines)


def _points(a: Rate, b: Rate) -> str:
    if a.value is None or b.value is None:
        return "n/a"
    return f"{(b.value - a.value) * 100:+.0f} pts"
