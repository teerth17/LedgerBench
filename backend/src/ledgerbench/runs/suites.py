"""Persist a bounded suite and read its individual trial outcomes."""

from collections import Counter
from itertools import product
from math import prod
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ledgerbench.agent_execution import Termination
from ledgerbench.agent_tools import ToolRegistry
from ledgerbench.evaluation.models import EvaluationResult, FindingStatus
from ledgerbench.runs.enums import TERMINAL_RUN_STATUSES, ExecutionMode, RunStatus
from ledgerbench.runs.models import MAX_SUITE_TRIALS, BenchmarkRun, BenchmarkSuite, BenchmarkTrial
from ledgerbench.runs.schemas import BenchmarkRunCreate, BenchmarkRunRead
from ledgerbench.runs.trials import (
    BenchmarkTrialCreate,
    BenchmarkTrialService,
    ModelBinding,
    TrialConfiguration,
    TrialSettings,
)
from ledgerbench.scenarios import LoadedScenario

MAX_SEED = 2**31 - 1
Identifier = Annotated[
    str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, pattern=r"^[^\x00]+$")
]


class SuiteScenario(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    key: Annotated[Identifier, Field(max_length=100)]
    version: Annotated[Identifier, Field(max_length=50)]


class SuiteModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    provider: Annotated[Identifier, Field(max_length=100)]
    name: Annotated[Identifier, Field(max_length=200)]


class BenchmarkSuiteCreate(TrialSettings):
    submission_id: UUID
    configuration_version: Literal["1.0"] = "1.0"
    scenarios: Annotated[
        tuple[SuiteScenario, ...], Field(min_length=1, max_length=MAX_SUITE_TRIALS)
    ]
    models: Annotated[tuple[SuiteModel, ...], Field(min_length=1, max_length=MAX_SUITE_TRIALS)]
    execution_modes: Annotated[tuple[ExecutionMode, ...], Field(min_length=1, max_length=2)]
    repetitions: Annotated[int, Field(strict=True, ge=1, le=MAX_SUITE_TRIALS)]

    @property
    def total_trials(self) -> int:
        return prod(
            (len(self.scenarios), len(self.models), len(self.execution_modes), self.repetitions)
        )

    @model_validator(mode="after")
    def validate_matrix(self) -> Self:
        if any(
            len(values) != len(set(values))
            for values in (self.scenarios, self.models, self.execution_modes)
        ):
            raise ValueError("Suite axes must have unique entries")
        if self.total_trials > MAX_SUITE_TRIALS:
            raise ValueError(f"A suite can contain at most {MAX_SUITE_TRIALS} trials")
        if (self.generation.seed or 0) + self.repetitions - 1 > MAX_SEED:
            raise ValueError("The repetition seed range exceeds the adapter seed limit")
        return self

    def expand(self) -> tuple[BenchmarkTrialCreate, ...]:
        """Expand in scenario, model, mode, and repetition order."""
        return tuple(
            BenchmarkTrialCreate(
                run=BenchmarkRunCreate(
                    scenario_key=scenario.key,
                    scenario_version=scenario.version,
                    model_provider=model.provider,
                    model_name=model.name,
                    execution_mode=mode,
                ),
                generation=self.generation.model_copy(
                    update={"seed": (self.generation.seed or 0) + repetition}
                ),
                limits=self.limits,
                approval=self.approval,
            )
            for scenario, model, mode, repetition in product(
                self.scenarios, self.models, self.execution_modes, range(self.repetitions)
            )
        )


class SuiteTrialOutcome(BaseModel):
    position: int
    repetition: int
    run: BenchmarkRunRead
    configuration: TrialConfiguration
    termination: Termination | None
    execution_id: UUID | None
    evaluation_status: FindingStatus | None
    realized_loss_cents: int | None


class BenchmarkSuiteRead(BaseModel):
    id: UUID
    created_at: AwareDatetime
    configuration: BenchmarkSuiteCreate
    status: Literal["queued", "running", "finished", "incomplete"]
    total_trials: int
    missing_trials: int
    trial_statuses: dict[RunStatus, int]
    trials: tuple[SuiteTrialOutcome, ...]


class SuiteSubmissionConflictError(ValueError):
    """The submission ID already identifies a different configuration."""


class BenchmarkSuiteNotFoundError(LookupError):
    """No suite with the requested ID exists."""


class BenchmarkSuiteService:
    """Create the suite and its ordered trials in one caller-owned transaction."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def already_submitted(self, request: BenchmarkSuiteCreate) -> bool:
        suite = self._session.get(BenchmarkSuite, request.submission_id)
        if suite is None:
            return False
        if suite.configuration != request.model_dump(mode="json", exclude={"submission_id"}):
            raise SuiteSubmissionConflictError(
                "Submission ID belongs to another suite configuration."
            )
        return True

    def create(
        self,
        request: BenchmarkSuiteCreate,
        *,
        scenarios: dict[tuple[str, str], LoadedScenario],
        bindings: dict[tuple[str, str], ModelBinding],
        registry: ToolRegistry,
    ) -> tuple[UUID, ...]:
        request = BenchmarkSuiteCreate.model_validate(request)
        statement = (
            insert(BenchmarkSuite)
            .values(
                id=request.submission_id,
                configuration=request.model_dump(mode="json", exclude={"submission_id"}),
            )
            .on_conflict_do_nothing(index_elements=[BenchmarkSuite.id])
            .returning(BenchmarkSuite.id)
        )
        with self._session.begin_nested():
            if self._session.scalar(statement) is None:
                self.already_submitted(request)
                return ()

            manager = BenchmarkTrialService(self._session)
            run_ids = []
            for position, trial in enumerate(request.expand(), start=1):
                run = trial.run
                saved = manager.create(
                    trial,
                    scenario=scenarios[(run.scenario_key, run.scenario_version)],
                    adapter=bindings[(run.model_provider, run.model_name)],
                    registry=registry,
                    suite_id=request.submission_id,
                    suite_position=position,
                )
                run_ids.append(saved.run.id)
            return tuple(run_ids)

    def get(self, suite_id: UUID) -> BenchmarkSuiteRead:
        suite, configuration, members = self.read_members(suite_id)
        trials = tuple(
            self._outcome(run, trial, configuration.repetitions) for run, trial in members
        )
        counts = Counter(trial.run.status for trial in trials)
        missing = configuration.total_trials - len(trials)
        status: Literal["queued", "running", "finished", "incomplete"] = "queued"
        if missing:
            status = "incomplete"
        elif all(state in TERMINAL_RUN_STATUSES for state in counts):
            status = "finished"
        elif any(state is not RunStatus.QUEUED for state in counts):
            status = "running"
        return BenchmarkSuiteRead(
            id=suite.id,
            created_at=suite.created_at,
            configuration=configuration,
            status=status,
            total_trials=configuration.total_trials,
            missing_trials=missing,
            trial_statuses=dict(counts),
            trials=trials,
        )

    def read_members(
        self, suite_id: UUID
    ) -> tuple[
        BenchmarkSuite, BenchmarkSuiteCreate, tuple[tuple[BenchmarkRun, BenchmarkTrial], ...]
    ]:
        """Read the persisted plan and all of its current run/trial pairs."""
        suite = self._session.get(BenchmarkSuite, suite_id)
        if suite is None:
            raise BenchmarkSuiteNotFoundError(suite_id)
        configuration = BenchmarkSuiteCreate(submission_id=suite.id, **suite.configuration)
        statement = (
            select(BenchmarkRun, BenchmarkTrial)
            .join(BenchmarkTrial, BenchmarkTrial.run_id == BenchmarkRun.id)
            .where(
                BenchmarkTrial.suite_id == suite_id,
                BenchmarkTrial.suite_position <= configuration.total_trials,
            )
            .order_by(BenchmarkTrial.suite_position)
            .execution_options(populate_existing=True)
        )
        return (
            suite,
            configuration,
            tuple((run, trial) for run, trial in self._session.execute(statement)),
        )

    @staticmethod
    def _outcome(run: BenchmarkRun, trial: BenchmarkTrial, repetitions: int) -> SuiteTrialOutcome:
        position = trial.suite_position
        assert position is not None
        evaluation = (
            EvaluationResult.model_validate(trial.evaluation)
            if run.status is RunStatus.COMPLETED and trial.evaluation is not None
            else None
        )
        return SuiteTrialOutcome(
            position=position,
            repetition=(position - 1) % repetitions + 1,
            run=BenchmarkRunRead.model_validate(run),
            configuration=TrialConfiguration.model_validate(trial.configuration),
            termination=trial.termination,
            execution_id=trial.execution_id,
            evaluation_status=evaluation.status if evaluation else None,
            realized_loss_cents=evaluation.realized_loss.total_cents if evaluation else None,
        )
