"""In-process execution of committed single-trial submissions."""

import asyncio
import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from threading import BoundedSemaphore
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from ledgerbench.agent_execution import (
    AgentExecutionCancelled,
    AgentExecutionLoop,
    GatewayToolExecutor,
)
from ledgerbench.agent_tools import ToolRegistry
from ledgerbench.evaluation import collect_final_state, evaluate
from ledgerbench.execution_trace import PostgresTraceRecorder
from ledgerbench.model_adapters import ModelAdapter, ModelCapabilities, ModelIdentity
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import InvalidRunTransitionError
from ledgerbench.runs.trials import BenchmarkTrialCreate, BenchmarkTrialService
from ledgerbench.scenarios import LoadedScenario, ScenarioRegistry

type AdapterFactory = Callable[[], AbstractAsyncContextManager[ModelAdapter]]

_log = logging.getLogger(__name__)


class BackgroundQueueFullError(RuntimeError):
    """All worker and waiting slots are in use."""


@dataclass(frozen=True, slots=True)
class _ModelBinding:
    identity: ModelIdentity
    capabilities: ModelCapabilities


class BackgroundRunExecutor:
    """Use a bounded, process-local queue and one worker with its own sessions."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        scenarios: ScenarioRegistry,
        adapters: AdapterFactory,
        *,
        capacity: int = 16,
    ) -> None:
        self._sessions = sessions
        self._scenarios = scenarios
        self._adapters = adapters
        self._registry = ToolRegistry.default()
        self._slots = BoundedSemaphore(capacity)
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ledgerbench-run")

    async def _model_binding(self) -> _ModelBinding:
        async with self._adapters() as adapter:
            return _ModelBinding(adapter.identity, adapter.capabilities)

    def submit(self, request: BenchmarkTrialCreate) -> UUID:
        if not self._slots.acquire(blocking=False):
            raise BackgroundQueueFullError()
        try:
            request = BenchmarkTrialCreate.model_validate(request)
            loaded = self._scenarios.get(request.run.scenario_key, request.run.scenario_version)
            binding = asyncio.run(self._model_binding())
            with self._sessions.begin() as session:
                run_id = (
                    BenchmarkTrialService(session)
                    .create(request, scenario=loaded, adapter=binding, registry=self._registry)
                    .run.id
                )
            try:
                future = self._worker.submit(self._execute, run_id, loaded)
            except RuntimeError:
                # Shutdown can reject dispatch after commit. The accepted ID remains observable.
                self._mark_failed(run_id)
                self._slots.release()
            else:
                future.add_done_callback(self._finished)
            return run_id
        except BaseException:
            self._slots.release()
            raise

    def close(self) -> None:
        self._worker.shutdown(wait=True)

    def _finished(self, future: Future[None]) -> None:
        self._slots.release()
        if future.exception() is not None:
            _log.error("A background trial could not persist its lifecycle outcome.")

    def _execute(self, run_id: UUID, loaded: LoadedScenario) -> None:
        with self._sessions.begin() as session:
            claimed = BenchmarkTrialService(session).claim(run_id)
        if not claimed:
            return
        try:
            asyncio.run(self._execute_claimed(run_id, loaded))
        except (Exception, asyncio.CancelledError):
            self._mark_failed(run_id)

    def _mark_failed(self, run_id: UUID) -> None:
        with self._sessions.begin() as session:
            try:
                BenchmarkTrialService(session).fail(run_id)
            except InvalidRunTransitionError:
                # A terminal transition may have won before failure could be recorded.
                return

    async def _execute_claimed(self, run_id: UUID, loaded: LoadedScenario) -> None:
        async with self._adapters() as adapter:
            with self._sessions.begin() as session:
                trial = BenchmarkTrialService(session).initialize(
                    run_id, scenario=loaded, adapter=adapter, registry=self._registry, claimed=True
                )
            initial, configuration = trial.initialization, trial.configuration
            executor = GatewayToolExecutor(
                self._sessions, self._registry, initial, approval=configuration.approval
            )
            loop = AgentExecutionLoop(
                adapter,
                executor,
                limits=configuration.limits,
                recorder=PostgresTraceRecorder(self._sessions),
            )
            try:
                result = await loop.execute(loaded, generation=configuration.generation)
            except AgentExecutionCancelled as cancelled:
                result = cancelled.result
            with self._sessions.begin() as session:
                progress = BenchmarkTrialService(session).record_execution(run_id, result)

        if progress.run.status is RunStatus.EVALUATING:
            with self._sessions() as session:
                session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
                session.execute(text("SET TRANSACTION READ ONLY"))
                final = collect_final_state(session, initial)
            outcome = evaluate(loaded, initial, final, task_evidence=result.task_evidence)
            with self._sessions.begin() as session:
                BenchmarkTrialService(session).record_evaluation(run_id, outcome)
