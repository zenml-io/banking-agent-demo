"""The desk: runs one ticket through the roles and returns a :class:`RunRecord`.

Control flow (multi-agent mode), per customer turn:

1. The planner (a model, not a hard-coded sequence) picks the next specialist.
2. The specialist runs with its own tools and writes its output to the case file.
3. Repeat until the planner hands over to the resolver, which executes approved
   actions, writes the reply and ends the turn.

Single-agent mode runs one model with every tool and the whole policy. It is
the control condition: a ticket that passes single-agent but fails multi-agent
points at the orchestration, not at the model.

The pipeline never raises for a failed run. Failures are classified into a
:class:`RunStatus` so that endpoint and harness problems can be separated from
model behaviour when results are analysed.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import asdict
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.exceptions import (
    ModelContextWindowExceededError,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
)
from pydantic_ai.usage import UsageLimits

from dispute_desk.agents.factory import ENTRY_KINDS, build_agent
from dispute_desk.agents.outputs import PlannerDecision, PolicyVerdict, Resolution
from dispute_desk.domain.enums import Role
from dispute_desk.knowledge.base import KnowledgeBase
from dispute_desk.llm.models import EndpointError, ModelFactory
from dispute_desk.memory.case_file import AgentReply, CaseFile, CustomerMessage
from dispute_desk.orchestration.context import build_prompt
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

Mode = Literal["multi", "single"]


class _RunFailed(Exception):
    def __init__(self, status: RunStatus, role: Role, cause: BaseException) -> None:
        super().__init__(str(cause))
        self.status = status
        self.role = role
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
        ticket: CaseInput,
        *,
        trial: int = 1,
        mode: Mode = "multi",
        observer: RunObserver | None = None,
    ) -> RunRecord:
        observer = observer or NullObserver()
        run_id = uuid.uuid4().hex[:12]
        recorder = SpanRecorder(
            run_id=run_id, ticket_id=ticket.id, trial=trial, on_span=observer.on_span
        )
        store = BankStore(self._seed, case_id=f"CASE-{ticket.id}", customer_id=ticket.customer_id)
        deps = DeskDeps(
            store=store,
            case_file=CaseFile(case_id=store.case.id),
            recorder=recorder,
            gate_enabled=self.settings.enforce_policy_gate and mode == "multi",
            faults=FaultPlan(dict(ticket.faults)),
            knowledge=self._knowledge,
        )
        roles = [Role.SINGLE] if mode == "single" else [r for r in Role if r is not Role.SINGLE]
        record = RunRecord(
            run_id=run_id,
            ticket_id=ticket.id,
            trial=trial,
            mode=mode,
            assignment={r.value: self.settings.roles[r] for r in roles},
        )
        session = _Session(self, ticket, deps, record, observer)

        started = time.perf_counter()
        try:
            for index, turn in enumerate(ticket.turns, start=1):
                session.begin_turn(index, turn.message, turn.advance_days, turn.events)
                if mode == "single":
                    await session.single_turn()
                else:
                    await session.multi_turn()
        except _RunFailed as failure:
            record.status = failure.status
            record.error_role = failure.role.value
            record.error_type = type(failure.cause).__name__
            record.error_message = str(failure.cause)[:1000]
        except Exception as exc:  # a bug in the harness, not model behaviour
            logger.exception("harness error on %s trial %s", ticket.id, trial)
            record.status = RunStatus.HARNESS_ERROR
            record.error_type = type(exc).__name__
            record.error_message = str(exc)[:1000]

        record.wall_time_ms = round((time.perf_counter() - started) * 1000, 3)
        record.action_log = list(store.action_log)
        record.retrievals = [asdict(event) for event in deps.retrievals]
        record.final_case_status = store.case.status.value
        record.final_state = store.snapshot()
        record.case_file = deps.case_file.model_dump(mode="json")
        record.spans = recorder.spans
        record.usage = Usage.from_spans(recorder.spans)
        record.usage_by_role = {
            role: Usage.from_spans([s for s in recorder.spans if s.role == role])
            for role in sorted({s.role for s in recorder.spans})
        }
        return record

    def agent_for(
        self, role: Role, recorder: SpanRecorder, session_name: str
    ) -> Agent[DeskDeps, Any]:
        """Build the agent that serves ``role`` in one run (cheap; no network)."""
        model = self._models.build(role, recorder)
        agent = build_agent(role, model, policy=self._policy, limits=self.settings.limits)
        if self.kitaru is not None:
            from dispute_desk.telemetry.kitaru_adapter import wrap_for_kitaru

            _, profile = self.settings.profile_for(role)
            agent = wrap_for_kitaru(
                agent,
                role=role,
                connection=self.kitaru,
                pricing=profile.pricing,
                session_name=session_name,
            )
        return agent


class _Session:
    """State for one run of one ticket."""

    def __init__(
        self,
        desk: DisputeDesk,
        ticket: CaseInput,
        deps: DeskDeps,
        record: RunRecord,
        observer: RunObserver,
    ) -> None:
        self._observer = observer
        self._desk = desk
        self._ticket = ticket
        self._deps = deps
        self._record = record
        self._invocations = 0

    def begin_turn(
        self, index: int, message: str, advance_days: int, events: list[dict[str, Any]]
    ) -> None:
        deps = self._deps
        if index > 1:
            deps.store.clock.advance(days=advance_days)
            for event in events:
                deps.store.apply_event(event)
            deps.store.reopen_case()
        deps.turn = index
        deps.recorder.turn = index
        # Approvals never carry across turns: the facts may have changed.
        deps.case_file.approvals = []
        deps.case_file.customer_messages.append(
            CustomerMessage(turn=index, at=deps.store.clock.now(), text=message.strip())
        )
        self._record.role_sequence.append([])
        self._observer.on_turn(index, message.strip())

    async def multi_turn(self) -> None:
        limits = self._desk.settings.limits
        for _ in range(limits.max_planner_steps):
            decision = await self._invoke(Role.PLANNER, instruction=None)
            assert isinstance(decision, PlannerDecision)
            role = Role(decision.next_step.value)
            output = await self._invoke(role, instruction=decision.instruction)
            self._record.role_sequence[-1].append(role.value)

            if isinstance(output, PolicyVerdict):
                self._deps.case_file.approvals = output.approved_actions()
            if isinstance(output, Resolution):
                self._reply(output)
                return
        raise _RunFailed(
            RunStatus.BUDGET_EXHAUSTED,
            Role.PLANNER,
            RuntimeError(
                f"planner used {limits.max_planner_steps} steps without reaching the resolver"
            ),
        )

    async def single_turn(self) -> None:
        output = await self._invoke(Role.SINGLE, instruction=None)
        assert isinstance(output, Resolution)
        self._record.role_sequence[-1].append(Role.SINGLE.value)
        self._reply(output)

    def _reply(self, resolution: Resolution) -> None:
        deps = self._deps
        deps.case_file.agent_replies.append(
            AgentReply(turn=deps.turn, at=deps.store.clock.now(), text=resolution.customer_message)
        )
        self._record.replies.append(resolution.customer_message)

    async def _invoke(self, role: Role, *, instruction: str | None) -> BaseModel:
        """Run one role once, record its output in the case file, and return it."""
        deps = self._deps
        deps.role = role
        self._invocations += 1
        session_name = (
            f"{self._ticket.id}/trial{self._record.trial}/t{deps.turn}/"
            f"{self._invocations:02d}-{role.value}"
        )
        agent = self._desk.agent_for(role, deps.recorder, session_name)
        recorded = self._desk.kitaru is not None and role in self._desk.kitaru.agent_ids
        self._observer.on_role_start(role, instruction)
        prompt = build_prompt(self._ticket, deps, role=role, instruction=instruction)
        limits = self._desk.settings.limits

        try:
            with deps.recorder.span(role=role.value, kind=SpanKind.ROLE_RUN, name=role.value):
                result = await agent.run(
                    prompt,
                    deps=deps,
                    usage_limits=UsageLimits(request_limit=limits.max_requests_per_role_run),
                )
        except EndpointError as exc:
            raise _RunFailed(RunStatus.ENDPOINT_ERROR, role, exc.cause) from exc
        except (
            UnexpectedModelBehavior,
            UsageLimitExceeded,
            ModelContextWindowExceededError,
        ) as exc:
            raise _RunFailed(RunStatus.MODEL_ERROR, role, exc) from exc
        except Exception as exc:
            # With recording on, the Kitaru adapter raises if it cannot create or
            # finish the session. Report that as what it is, not as a harness bug.
            if recorded and type(exc).__module__.startswith("kitaru"):
                raise _RunFailed(RunStatus.RECORDING_ERROR, role, exc) from exc
            raise
        if recorded:
            self._record.kitaru_sessions.append(session_name)

        output: BaseModel = result.output
        self._observer.on_role_output(role, output)
        deps.case_file.add(
            turn=deps.turn,
            role=role,
            kind=ENTRY_KINDS[role],
            at=deps.store.clock.now(),
            content=output,
        )
        return output
