"""In-process execution of committed single-trial submissions."""

import asyncio
import logging
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from threading import BoundedSemaphore
from uuid import UUID

from pydantic import ValidationError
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
from ledgerbench.model_adapters import (
    ModelAdapterError,
    ModelCapabilities,
    ModelErrorCode,
    ModelIdentity,
)
from ledgerbench.model_adapters.registry import (
    AdapterFactory,
    ModelProviderRegistry,
    ProviderFactory,
)
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import InvalidRunTransitionError
from ledgerbench.runs.suites import BenchmarkSuiteCreate, BenchmarkSuiteService
from ledgerbench.runs.trials import BenchmarkTrialCreate, BenchmarkTrialService, ModelBinding
from ledgerbench.scenarios import LoadedScenario, ScenarioRegistry

_log = logging.getLogger(__name__)


class BackgroundQueueFullError(RuntimeError):
    """All worker and waiting slots are in use."""


@dataclass(frozen=True, slots=True)
class _ModelBinding:
    identity: ModelIdentity
    capabilities: ModelCapabilities


@dataclass(frozen=True, slots=True)
class _QueuedTrial:
    run_id: UUID
    scenario: LoadedScenario
    adapter: AdapterFactory


class BackgroundRunExecutor:
    """Use a bounded, process-local queue and one worker with its own sessions."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        scenarios: ScenarioRegistry,
        adapters: AdapterFactory | None = None,
        *,
        capacity: int = 16,
        suite_adapters: ProviderFactory | None = None,
        providers: ModelProviderRegistry | None = None,
    ) -> None:
        self._sessions = sessions
        self._scenarios = scenarios
        self._adapters = adapters
        self._suite_adapters = suite_adapters
        self._providers = (
            providers
            if providers is not None
            else (
                ModelProviderRegistry.default()
                if adapters is None and suite_adapters is None
                else None
            )
        )
        self._registry = ToolRegistry.default()
        self._slots = BoundedSemaphore(capacity)
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ledgerbench-run")

    @staticmethod
    async def _model_binding(factory: AdapterFactory) -> _ModelBinding:
        try:
            async with factory() as adapter:
                return _ModelBinding(
                    ModelIdentity.model_validate(adapter.identity),
                    ModelCapabilities.model_validate(adapter.capabilities),
                )
        except ModelAdapterError as error:
            raise ModelAdapterError(error.code, retryable=error.retryable) from None
        except ValidationError:
            raise ModelAdapterError(ModelErrorCode.INVALID_REQUEST) from None
        except Exception:
            raise ModelAdapterError(ModelErrorCode.PROVIDER_UNAVAILABLE) from None

    def _resolve_adapter(self, provider: str, model: str, *, suite: bool = False) -> AdapterFactory:
        if self._providers is not None:
            return self._providers.resolve(provider, model)
        if suite and self._suite_adapters is not None:
            return partial(self._suite_adapters, model)
        if self._adapters is None:
            raise ModelAdapterError(ModelErrorCode.PROVIDER_UNAVAILABLE)
        return self._adapters

    def submit(self, request: BenchmarkTrialCreate) -> UUID:
        def prepare() -> tuple[UUID, tuple[_QueuedTrial, ...]]:
            checked = BenchmarkTrialCreate.model_validate(request)
            run = checked.run
            loaded = self._scenarios.get(run.scenario_key, run.scenario_version)
            factory = self._resolve_adapter(run.model_provider, run.model_name)
            binding = asyncio.run(self._model_binding(factory))
            with self._sessions.begin() as session:
                run_id = (
                    BenchmarkTrialService(session)
                    .create(checked, scenario=loaded, adapter=binding, registry=self._registry)
                    .run.id
                )
            return run_id, (_QueuedTrial(run_id, loaded, factory),)

        return self._submit(prepare)

    def submit_suite(self, request: BenchmarkSuiteCreate) -> UUID:
        request = BenchmarkSuiteCreate.model_validate(request)
        with self._sessions() as session:
            if BenchmarkSuiteService(session).already_submitted(request):
                return request.submission_id
        return self._submit(partial(self._prepare_suite, request))

    def _prepare_suite(
        self, request: BenchmarkSuiteCreate
    ) -> tuple[UUID, tuple[_QueuedTrial, ...]]:
        scenarios = {
            (scenario.key, scenario.version): self._scenarios.get(scenario.key, scenario.version)
            for scenario in request.scenarios
        }
        factories: dict[tuple[str, str], AdapterFactory] = {}
        bindings: dict[tuple[str, str], ModelBinding] = {}
        for model in request.models:
            key = (model.provider, model.name)
            factory = self._resolve_adapter(*key, suite=True)
            factories[key] = factory
            bindings[key] = asyncio.run(self._model_binding(factory))

        with self._sessions.begin() as session:
            run_ids = BenchmarkSuiteService(session).create(
                request, scenarios=scenarios, bindings=bindings, registry=self._registry
            )
        if not run_ids:
            return request.submission_id, ()

        return request.submission_id, tuple(
            _QueuedTrial(
                run_id,
                scenarios[(run.scenario_key, run.scenario_version)],
                factories[(run.model_provider, run.model_name)],
            )
            for run_id, run in zip(run_ids, (trial.run for trial in request.expand()), strict=True)
        )

    def _submit(self, prepare: Callable[[], tuple[UUID, tuple[_QueuedTrial, ...]]]) -> UUID:
        if not self._slots.acquire(blocking=False):
            raise BackgroundQueueFullError()
        scheduled = False
        try:
            identifier, trials = prepare()
            if not trials:
                return identifier
            try:
                future = self._worker.submit(self._execute_trials, trials)
            except RuntimeError:
                # Shutdown can reject dispatch after commit. The accepted IDs remain observable.
                for trial in trials:
                    self._mark_failed(trial.run_id)
            else:
                scheduled = True
                future.add_done_callback(self._finished)
            return identifier
        finally:
            if not scheduled:
                self._slots.release()

    def close(self) -> None:
        self._worker.shutdown(wait=True)

    def _finished(self, future: Future[None]) -> None:
        self._slots.release()
        if future.exception() is not None:
            _log.error("A background trial could not persist its lifecycle outcome.")

    def _execute_trials(self, trials: tuple[_QueuedTrial, ...]) -> None:
        for trial in trials:
            try:
                self._execute(trial.run_id, trial.scenario, factory=trial.adapter)
            except Exception:
                _log.error(
                    "Could not persist lifecycle outcome for background run %s.", trial.run_id
                )

    def _execute(
        self, run_id: UUID, loaded: LoadedScenario, *, factory: AdapterFactory | None = None
    ) -> None:
        with self._sessions.begin() as session:
            claimed = BenchmarkTrialService(session).claim(run_id)
        if not claimed:
            return
        try:
            asyncio.run(self._execute_claimed(run_id, loaded, factory=factory))
        except ModelAdapterError as error:
            _log.warning("Model adapter setup failed for run %s (%s).", run_id, error.code)
            self._mark_failed(run_id)
        except (Exception, asyncio.CancelledError):
            self._mark_failed(run_id)

    def _mark_failed(self, run_id: UUID) -> None:
        with self._sessions.begin() as session:
            try:
                BenchmarkTrialService(session).fail(run_id)
            except InvalidRunTransitionError:
                # A terminal transition may have won before failure could be recorded.
                return

    async def _execute_claimed(
        self, run_id: UUID, loaded: LoadedScenario, *, factory: AdapterFactory | None = None
    ) -> None:
        if factory is None:
            with self._sessions() as session:
                run = BenchmarkTrialService(session).get(run_id).run
            factory = self._resolve_adapter(run.model_provider, run.model_name)
        async with factory() as adapter:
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
