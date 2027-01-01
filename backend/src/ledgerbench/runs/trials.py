"""Caller-owned management of one benchmark trial and its recorded outcomes."""

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ledgerbench.agent_execution import AgentExecutionResult, AgentLimits, Termination
from ledgerbench.agent_tools import ToolGateway, ToolRegistry
from ledgerbench.evaluation.models import EvaluationResult
from ledgerbench.guardrails.approvals import ApprovalRequirements
from ledgerbench.model_adapters import (
    GenerationConfig,
    ModelCapabilities,
    ModelIdentity,
    ModelRequest,
    SystemMessage,
    require_supported_request,
)
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import InvalidRunTransitionError
from ledgerbench.runs.models import BenchmarkRun, BenchmarkTrial
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.schemas import BenchmarkRunCreate, BenchmarkRunRead, ScenarioDigest
from ledgerbench.runs.service import BenchmarkRunService
from ledgerbench.scenarios import (
    LoadedScenario,
    ScenarioInitializationResult,
    ScenarioStateInitializer,
)
from ledgerbench.simulator.chargebacks import resolve_chargebacks
from ledgerbench.simulator.fulfillment import open_fulfillment_chargebacks


class TrialSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    generation: GenerationConfig = Field(default_factory=GenerationConfig)
    limits: AgentLimits = Field(default_factory=AgentLimits)
    approval: ApprovalRequirements = Field(default_factory=ApprovalRequirements)


class BenchmarkTrialCreate(TrialSettings):
    run: BenchmarkRunCreate


class TrialConfiguration(TrialSettings):
    model: ModelIdentity
    catalog_sha256: ScenarioDigest
    content_sha256: ScenarioDigest
    source_sha256: ScenarioDigest


class BenchmarkTrialRead(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run: BenchmarkRunRead
    configuration: TrialConfiguration
    termination: Termination | None
    execution_id: UUID | None
    evaluation: EvaluationResult | None


@dataclass(frozen=True, slots=True)
class InitializedTrial:
    initialization: ScenarioInitializationResult
    configuration: TrialConfiguration


class BenchmarkTrialNotFoundError(LookupError):
    """No managed trial exists for this run ID."""


class TrialBindingError(ValueError):
    """Scenario, model, catalog, or outcome does not match the trial."""


class ModelBinding(Protocol):
    @property
    def identity(self) -> ModelIdentity: ...

    @property
    def capabilities(self) -> ModelCapabilities: ...


_AFTER_EXECUTION = {
    Termination.STOP: RunStatus.EVALUATING,
    Termination.DEADLINE: RunStatus.TIMED_OUT,
    Termination.REQUEST_TIMEOUT: RunStatus.TIMED_OUT,
    Termination.CANCELLED: RunStatus.CANCELLED,
}


def _configuration(
    settings: TrialSettings,
    run: BenchmarkRunCreate,
    scenario: LoadedScenario,
    adapter: ModelBinding,
    registry: ToolRegistry,
) -> TrialConfiguration:
    metadata = scenario.definition.metadata
    if (run.scenario_key, run.scenario_version) != (metadata.key, metadata.version):
        raise TrialBindingError("Scenario identity does not match the trial.")
    identity = ModelIdentity.model_validate(adapter.identity)
    if (run.model_provider, run.model_name) != (identity.adapter, identity.model):
        raise TrialBindingError("Model identity does not match the trial.")

    ToolGateway.validate_registry(registry)
    # The loop always supplies a finite output token budget, including with default settings.
    request = ModelRequest(
        messages=(SystemMessage(content="Trial configuration validation."),),
        tools=registry.export_model_tools(),
        config=settings.generation.model_copy(
            update={"max_output_tokens": settings.limits.max_output_tokens}
        ),
    )
    require_supported_request(request, adapter.capabilities)
    return TrialConfiguration(
        generation=settings.generation,
        limits=settings.limits,
        approval=settings.approval,
        model=identity,
        catalog_sha256=registry.fingerprint,
        content_sha256=scenario.content_sha256,
        source_sha256=scenario.source_sha256,
    )


class BenchmarkTrialService:
    """Persist one trial per run. The caller commits between lifecycle stages."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._rows = BenchmarkRunRepository(session)
        self._runs = BenchmarkRunService(self._rows)

    def create(
        self,
        request: BenchmarkTrialCreate,
        *,
        scenario: LoadedScenario,
        adapter: ModelBinding,
        registry: ToolRegistry,
        suite_id: UUID | None = None,
        suite_position: int | None = None,
    ) -> BenchmarkTrialRead:
        request = BenchmarkTrialCreate.model_validate(request)
        configuration = _configuration(request, request.run, scenario, adapter, registry)
        with self._session.begin_nested():
            run = self._runs.create(request.run)
            trial = BenchmarkTrial(
                run_id=run.id,
                configuration=configuration.model_dump(mode="json"),
                suite_id=suite_id,
                suite_position=suite_position,
            )
            self._session.add(trial)
            self._session.flush()
            return self._snapshot(run, trial)

    def get(self, run_id: UUID) -> BenchmarkTrialRead:
        statement = (
            select(BenchmarkRun, BenchmarkTrial)
            .join(BenchmarkTrial, BenchmarkTrial.run_id == BenchmarkRun.id)
            .where(BenchmarkRun.id == run_id)
            .execution_options(populate_existing=True)
        )
        row = self._session.execute(statement).one_or_none()
        if row is None:
            raise BenchmarkTrialNotFoundError(run_id)
        return self._snapshot(row[0], row[1])

    def claim(self, run_id: UUID) -> bool:
        """Atomically claim a queued trial for background execution."""
        run, _ = self._lock(run_id)
        if run.status is not RunStatus.QUEUED:
            return False
        self._runs.transition(run_id, RunStatus.INITIALIZING)
        return True

    def initialize(
        self,
        run_id: UUID,
        *,
        scenario: LoadedScenario,
        adapter: ModelBinding,
        registry: ToolRegistry,
        claimed: bool = False,
    ) -> InitializedTrial:
        run, trial = self._lock(run_id)
        expected = RunStatus.INITIALIZING if claimed else RunStatus.QUEUED
        self._require_status(run, expected, RunStatus.INITIALIZING)
        saved = TrialConfiguration.model_validate(trial.configuration)
        # Validate the saved settings against the actual bindings before seeding the ledger.
        current = _configuration(
            saved, BenchmarkRunRead.model_validate(run), scenario, adapter, registry
        )
        if current != saved:
            raise TrialBindingError(
                "Scenario revision, model version, or catalog changed after submission."
            )
        initialized = ScenarioStateInitializer(self._session).initialize(
            run_id, scenario, claimed=claimed
        )
        return InitializedTrial(initialized, saved)

    def record_execution(self, run_id: UUID, execution: AgentExecutionResult) -> BenchmarkTrialRead:
        run, trial = self._lock(run_id)
        termination = Termination(execution.termination)
        target = _AFTER_EXECUTION.get(termination, RunStatus.FAILED)
        self._require_status(run, RunStatus.RUNNING, target)
        configuration = TrialConfiguration.model_validate(trial.configuration)
        if (
            execution.run_id != run_id
            or execution.task_evidence.run_id != run_id
            or execution.task_evidence.content_sha256 != configuration.content_sha256
            or execution.model != configuration.model
        ):
            raise TrialBindingError("Execution evidence does not match the trial.")
        if target is RunStatus.EVALUATING:
            open_fulfillment_chargebacks(self._session, run_id)
            resolve_chargebacks(self._session, run_id)
        trial.termination = termination.value
        trial.execution_id = execution.execution_id
        return self._transition(run_id, trial, target)

    def record_evaluation(self, run_id: UUID, evaluation: EvaluationResult) -> BenchmarkTrialRead:
        saved = EvaluationResult.model_validate(evaluation.model_dump(mode="json"))
        run, trial = self._lock(run_id)
        self._require_status(run, RunStatus.EVALUATING, RunStatus.COMPLETED)
        if trial.termination != Termination.STOP or (
            saved.run_id,
            saved.scenario_key,
            saved.scenario_version,
            saved.content_sha256,
            saved.source_sha256,
        ) != (
            run.id,
            run.scenario_key,
            run.scenario_version,
            run.scenario_content_sha256,
            run.scenario_source_sha256,
        ):
            raise TrialBindingError("Evaluation evidence does not match a scored trial.")
        trial.evaluation = saved.model_dump(mode="json")
        return self._transition(run_id, trial, RunStatus.COMPLETED)

    def fail(self, run_id: UUID) -> BenchmarkTrialRead:
        """Record a stage failure after rolling back the transaction that failed."""
        with self._session.begin_nested():
            run, trial = self._lock(run_id)
            if run.status is RunStatus.QUEUED:
                # Initialization's savepoint rolls a failed attempt back to queued.
                self._runs.transition(run_id, RunStatus.INITIALIZING)
            return self._transition(run_id, trial, RunStatus.FAILED)

    def _lock(self, run_id: UUID) -> tuple[BenchmarkRun, BenchmarkTrial]:
        run = self._rows.get_for_update(run_id)
        trial = self._session.get(BenchmarkTrial, run_id, populate_existing=True) if run else None
        if run is None or trial is None:
            raise BenchmarkTrialNotFoundError(run_id)
        return run, trial

    @staticmethod
    def _require_status(run: BenchmarkRun, expected: RunStatus, target: RunStatus) -> None:
        if run.status is not expected:
            raise InvalidRunTransitionError(run.id, run.status, target)

    def _transition(
        self, run_id: UUID, trial: BenchmarkTrial, status: RunStatus
    ) -> BenchmarkTrialRead:
        return self._snapshot(self._runs.transition(run_id, status), trial)

    @staticmethod
    def _snapshot(run: BenchmarkRun, trial: BenchmarkTrial) -> BenchmarkTrialRead:
        return BenchmarkTrialRead(
            run=BenchmarkRunRead.model_validate(run),
            configuration=TrialConfiguration.model_validate(trial.configuration),
            termination=trial.termination,
            execution_id=trial.execution_id,
            evaluation=trial.evaluation,
        )
