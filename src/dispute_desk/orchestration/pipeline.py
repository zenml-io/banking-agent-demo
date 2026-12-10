"""The desk: runs one case through the agent and returns a :class:`RunRecord`.

For each customer turn the agent gets a short case context and the customer's
message, works with its tools until it has a result, and replies. Later turns
continue the same conversation: the earlier messages, tool calls and results
stay in the model's context, which is the agent's memory of the case.

A run never raises. Failures are classified into a :class:`RunStatus` so that
endpoint, recording and harness problems can be told apart from model behaviour.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from pydantic_ai import capture_run_messages
from pydantic_ai.exceptions import (
    ModelAPIError,
    ModelContextWindowExceededError,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
)
from pydantic_ai.messages import ModelMessage, ModelMessagesTypeAdapter
from pydantic_ai.usage import UsageLimits

from dispute_desk.agents.factory import build_agent
from dispute_desk.agents.outputs import Resolution
from dispute_desk.domain.enums import ActionOutcome
from dispute_desk.knowledge.base import KnowledgeBase
from dispute_desk.llm.models import EndpointError, ModelFactory
from dispute_desk.orchestration.observer import NullObserver, RunObserver
from dispute_desk.orchestration.records import RunRecord, RunStatus, Usage
from dispute_desk.policy.loader import Policy
from dispute_desk.settings import Settings
from dispute_desk.store.bank_store import BankStore, SeedData
from dispute_desk.telemetry.spans import SpanKind, SpanRecorder
from dispute_desk.tickets import CaseInput
from dispute_desk.tools.context import DeskDeps, FaultPlan

if TYPE_CHECKING:
    from dispute_desk.telemetry.kitaru_adapter import KitaruConnection

logger = logging.getLogger(__name__)

_FREE_TEXT = {"reason", "summary", "evidence_summary"}


class _RunFailed(Exception):
    def __init__(self, status: RunStatus, cause: BaseException) -> None:
        super().__init__(str(cause))
        self.status = status
        self.cause = cause


class DisputeDesk:
    def __init__(
        self,
        *,
        settings: Settings,
        model_factory: ModelFactory,
        policy: Policy,
        seed: SeedData,
        knowledge: KnowledgeBase | None = None,
        kitaru: KitaruConnection | None = None,
    ) -> None:
        self.settings = settings
        self.kitaru = kitaru
        self._models = model_factory
        self._policy = policy
        self._seed = seed
        self._knowledge = knowledge if knowledge is not None else KnowledgeBase([])

    async def run(
        self,
        case: CaseInput,
        *,
        trial: int = 1,
        observer: RunObserver | None = None,
        upto_turn: int | None = None,
        record_turns: set[int] | None = None,
        session_name: str | None = None,
    ) -> RunRecord:
        """Run a case and return everything that happened.

        Args:
            upto_turn: Stop after this customer turn (default: run them all).
            record_turns: The turns to record to Kitaru (default: all). A replay of
                turn N re-runs turns 1..N-1 unrecorded, to rebuild the state of the
                case and the conversation, and records turn N only.
            session_name: Kitaru session name for the recorded turn; the default is
                ``<case>/<profile>/trial<n>/t<turn>``.
        """
        observer = observer or NullObserver()
        run_id = uuid.uuid4().hex[:12]
        recorder = SpanRecorder(
            run_id=run_id, ticket_id=case.id, trial=trial, on_span=observer.on_span
        )
        store = BankStore(self._seed, case_id=f"CASE-{case.id}", customer_id=case.customer_id)
        deps = DeskDeps(
            store=store,
            recorder=recorder,
            faults=FaultPlan(dict(case.faults)),
            knowledge=self._knowledge,
        )
        record = RunRecord(
            run_id=run_id,
            ticket_id=case.id,
            trial=trial,
            profile=self.settings.profile,
            model=self.settings.active.model,
        )

        started = time.perf_counter()
        history: list[ModelMessage] = []
        try:
            for index, turn in enumerate(case.turns, start=1):
                if upto_turn is not None and index > upto_turn:
                    break
                if index > 1:
                    store.clock.advance(days=turn.advance_days)
                    for event in turn.events:
                        store.apply_event(event)
                deps.turn = index
                recorder.turn = index
                message = turn.message.strip()
                observer.on_turn(index, message)
                recorded = record_turns is None or index in record_turns
                resolution, history = await self._turn(
                    case, deps, record, message, history, to_kitaru=recorded, name=session_name
                )
                record.replies.append(resolution.customer_message)
                record.rationales.append(resolution.rationale)
                observer.on_resolution(index, resolution)
        except _RunFailed as failure:
            record.status = failure.status
            record.error_type = type(failure.cause).__name__
            record.error_message = str(failure.cause)
        except Exception as exc:  # a bug in the harness, not model behaviour
            logger.exception("harness error on %s trial %s", case.id, trial)
            record.status = RunStatus.HARNESS_ERROR
            record.error_type = type(exc).__name__
            record.error_message = str(exc)

        record.wall_time_ms = round((time.perf_counter() - started) * 1000, 3)
        record.action_log = list(store.action_log)
        record.retrievals = [asdict(event) for event in deps.retrievals]
        record.final_case_status = store.case.status.value
        record.final_state = store.snapshot()
        record.spans = recorder.spans
        record.usage = Usage.from_spans(recorder.spans)
        return record

    @staticmethod
    def _note_session(record: RunRecord, name: str, recording: bool) -> None:
        if recording and name not in record.kitaru_sessions:
            record.kitaru_sessions.append(name)

    async def _turn(
        self,
        case: CaseInput,
        deps: DeskDeps,
        record: RunRecord,
        message: str,
        history: list[ModelMessage],
        *,
        to_kitaru: bool = True,
        name: str | None = None,
    ) -> tuple[Resolution, list[ModelMessage]]:
        """Handle one customer message. Returns the result and the updated conversation."""
        session_name = name or f"{case.id}/{self.settings.profile}/trial{record.trial}/t{deps.turn}"
        recording = self.kitaru is not None and to_kitaru
        agent: Any = build_agent(
            self._models.build(deps.recorder), policy=self._policy, limits=self.settings.limits
        )
        if recording and self.kitaru is not None:
            from dispute_desk.telemetry.kitaru_adapter import wrap_for_kitaru

            agent = wrap_for_kitaru(
                agent,
                connection=self.kitaru,
                settings=self.settings,
                session_name=session_name,
            )
        settings_of = getattr(self._models, "model_settings", None)
        model_settings = settings_of() if settings_of is not None else None

        limits = UsageLimits(request_limit=self.settings.limits.max_requests_per_turn)
        try:
            # Everything exchanged with the model, in full, kept even if the turn fails:
            # the instructions, each request and response, and every tool result.
            with capture_run_messages() as exchanged:
                try:
                    with deps.recorder.span(kind=SpanKind.TURN, name=f"turn {deps.turn}"):
                        result = await agent.run(
                            turn_prompt(case, deps, message),
                            deps=deps,
                            message_history=history or None,
                            usage_limits=limits,
                            model_settings=model_settings,
                        )
                finally:
                    if exchanged:
                        record.messages = ModelMessagesTypeAdapter.dump_python(
                            exchanged, mode="json"
                        )
        except EndpointError as exc:
            self._note_session(record, session_name, recording)
            raise _RunFailed(RunStatus.ENDPOINT_ERROR, exc.cause) from exc
        except (
            UnexpectedModelBehavior,
            UsageLimitExceeded,
            ModelContextWindowExceededError,
        ) as exc:
            # The session exists in Kitaru as a failed one. It belongs in the baseline:
            # a ticket the model could not finish is a result, not a gap.
            self._note_session(record, session_name, recording)
            raise _RunFailed(RunStatus.MODEL_ERROR, exc) from exc
        except ModelAPIError as exc:
            # The provider refused or failed the request (rate limit, outage, bad
            # gateway). In a Kitaru replay with a model override the request goes
            # through PydanticAI's own client, not ours, so it surfaces here.
            self._note_session(record, session_name, recording)
            raise _RunFailed(RunStatus.ENDPOINT_ERROR, exc) from exc
        except Exception as exc:
            # With recording on, the Kitaru adapter raises if it cannot create or
            # finish the session. Report that as what it is, not as a harness bug.
            if recording and type(exc).__module__.startswith("kitaru"):
                raise _RunFailed(RunStatus.RECORDING_ERROR, exc) from exc
            raise
        self._note_session(record, session_name, recording)
        record.messages = ModelMessagesTypeAdapter.dump_python(result.all_messages(), mode="json")
        return result.output, result.all_messages()


def turn_prompt(case: CaseInput, deps: DeskDeps, message: str) -> str:
    """The user message for one turn: a short case context, then the customer's words.

    The context is rebuilt from the store every turn, so the agent always sees the
    current date, case status and the actions on record, even on a case that is
    reopened days later.
    """
    now = deps.store.clock.now()
    store = deps.store
    customer = case.customer_id or "(none provided)"
    context = [
        f"Today's date: {now:%A, %d %B %Y} ({now:%Y-%m-%d})",
        f"Case id: {store.case.id}",
        f"Case status: {store.case.status.value}",
        f"Channel: {case.channel}",
        f"Authenticated: {'true' if case.authenticated else 'false'}",
        f"Customer id on the case: {customer}",
        f"Turn: {deps.turn}",
        "Actions already taken on this case:",
        *_actions_on_record(deps),
    ]
    return (
        "<case_context>\n" + "\n".join(context) + "\n</case_context>\n\n"
        f"<customer_message>\n{message}\n</customer_message>"
    )


def _actions_on_record(deps: DeskDeps) -> list[str]:
    executed = [r for r in deps.store.action_log if r.outcome is ActionOutcome.EXECUTED]
    if not executed:
        return ["- (none)"]
    lines = []
    for record in executed:
        params = ", ".join(f"{k}={v}" for k, v in record.params.items() if k not in _FREE_TEXT)
        lines.append(f"- turn {record.turn}: {record.action.value}({params}) [ref {record.detail}]")
    return lines
