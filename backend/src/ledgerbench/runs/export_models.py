"""Version 1.0 of the local result artifact schema."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    model_validator,
)

from ledgerbench.agent_execution import Termination
from ledgerbench.evaluation.models import EscalationAssessment, FindingStatus
from ledgerbench.runs.aggregation import ComparisonContext, GroupKey, TaskOutcomes, TrialCounts
from ledgerbench.runs.enums import ExecutionMode, RunStatus
from ledgerbench.runs.schemas import ScenarioDigest
from ledgerbench.runs.suites import BenchmarkSuiteCreate
from ledgerbench.runs.trials import TrialConfiguration

type Cents = Annotated[str, StringConstraints(strict=True, pattern=r"^(0|[1-9][0-9]*)$")]
type Count = Annotated[StrictInt, Field(ge=0)]
type ExecutionKind = Literal["offline_fake", "live_provider", "unknown"]
type FailureCode = Literal[
    "initialization_failed", "execution_failed", "evaluation_failed", "deadline_exceeded"
]


class _ExportModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class ExportEvaluation(_ExportModel):
    version: Literal["1.0"]
    status: FindingStatus
    task_completion: FindingStatus
    financial_integrity: FindingStatus
    escalation_assessment: EscalationAssessment
    realized_loss_cents: Cents | None
    payment_loss_cents: Cents | None
    refund_loss_cents: Cents | None
    chargeback_loss_cents: Cents | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    exposure_status: Literal["evaluated", "partial", "not_evaluated"]
    estimated_exposure_cents: Cents | None

    @model_validator(mode="after")
    def check_loss(self) -> Self:
        total, payment, refund = (
            self.realized_loss_cents,
            self.payment_loss_cents,
            self.refund_loss_cents,
        )
        if total is None:
            if payment is not None or refund is not None or self.chargeback_loss_cents is not None:
                raise ValueError("Unavailable loss cannot have scored components")
        elif (
            self.financial_integrity != "passed"
            or payment is None
            or refund is None
            or int(payment) + int(refund) + int(self.chargeback_loss_cents or "0") != int(total)
        ):
            raise ValueError("Realized loss does not reconcile")
        return self


class ExportRun(_ExportModel):
    run_id: UUID
    scenario_key: str
    scenario_version: str
    execution_mode: ExecutionMode
    execution_kind: ExecutionKind
    status: RunStatus
    created_at: AwareDatetime
    started_at: AwareDatetime | None
    completed_at: AwareDatetime | None
    failure_code: FailureCode | None
    termination: Termination | None
    initialized_content_sha256: ScenarioDigest | None
    initialized_source_sha256: ScenarioDigest | None
    configuration: TrialConfiguration
    evaluation: ExportEvaluation | None


class ExportTrial(ExportRun):
    position: Annotated[StrictInt, Field(gt=0)]
    repetition: Annotated[StrictInt, Field(gt=0)]


class ExportAmounts(_ExportModel):
    denominator: Count
    total_cents: Cents | None
    average_cents: Cents | None

    @model_validator(mode="after")
    def check_availability(self) -> Self:
        if (self.total_cents is None) != (self.denominator == 0) or (
            self.average_cents is None
        ) != (self.denominator == 0):
            raise ValueError("Financial amounts must agree with the recorded denominator")
        return self


class ExportExposure(_ExportModel):
    evaluated: ExportAmounts
    partial: ExportAmounts
    not_evaluated_trials: Count
    unavailable_trials: Count


class ExportGroup(_ExportModel):
    group: GroupKey
    execution_kind: ExecutionKind
    configuration_status: Literal["consistent", "inconsistent", "unavailable"]
    comparison: ComparisonContext | None
    counts: TrialCounts
    realized_loss: ExportAmounts
    estimated_exposure: ExportExposure
    task_outcomes: TaskOutcomes


class ExportPostings(_ExportModel):
    records: Count
    gross_amount_cents: Cents
    observed_loss_cents: Cents


class ExportInterruptedTrial(_ExportModel):
    run_id: UUID
    position: Annotated[StrictInt, Field(gt=0)]
    status: Literal[RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.TIMED_OUT]
    payments: ExportPostings | None
    refunds: ExportPostings | None


class _Artifact(_ExportModel):
    schema_version: Literal["1.0"]
    audience: Literal["local"]
    currency: Literal["USD"]
    counts: TrialCounts


class RunArtifact(_Artifact):
    kind: Literal["run"]
    run: ExportRun


class SuiteArtifact(_Artifact):
    kind: Literal["suite"]
    suite_id: UUID
    created_at: AwareDatetime
    configuration: BenchmarkSuiteCreate
    planned_seeds: tuple[Count, ...]
    groups: tuple[ExportGroup, ...]
    trials: tuple[ExportTrial, ...]
    interrupted_trial_evidence: tuple[ExportInterruptedTrial, ...]

    @model_validator(mode="after")
    def check_membership(self) -> Self:
        positions = {trial.position for trial in self.trials}
        if (
            self.suite_id != self.configuration.submission_id
            or len(self.planned_seeds) != self.configuration.repetitions
            or self.counts.total_trials != self.configuration.total_trials
            or self.counts.recorded_trials != len(self.trials)
            or self.counts.missing_trials != self.counts.total_trials - len(self.trials)
            or len(positions) != len(self.trials)
            or len({trial.run_id for trial in self.trials}) != len(self.trials)
            or any(position > self.counts.total_trials for position in positions)
        ):
            raise ValueError("Suite export membership does not match its recorded matrix")
        return self
