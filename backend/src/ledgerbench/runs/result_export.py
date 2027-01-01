"""Project recorded results into local, allowlisted artifacts."""

from collections import Counter
from typing import cast
from uuid import UUID

from sqlalchemy.orm import Session

from ledgerbench.agent_execution import Termination
from ledgerbench.evaluation.models import EvaluationResult
from ledgerbench.runs.aggregation import (
    AmountMetrics,
    ConfirmedPostings,
    GroupResults,
    SuiteResultsService,
    TrialCounts,
    reconciled_loss,
    recorded_evaluation,
)
from ledgerbench.runs.export_models import (
    ExecutionKind,
    ExportAmounts,
    ExportEvaluation,
    ExportExposure,
    ExportGroup,
    ExportInterruptedTrial,
    ExportPostings,
    ExportRun,
    ExportTrial,
    FailureCode,
    RunArtifact,
    SuiteArtifact,
)
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.runs.schemas import BenchmarkRunRead
from ledgerbench.runs.trials import BenchmarkTrialService, TrialConfiguration

_FAILURE_CODES = frozenset(
    {"initialization_failed", "execution_failed", "evaluation_failed", "deadline_exceeded"}
)


def _execution_kind(provider: str) -> ExecutionKind:
    match provider:
        case "fake":
            return "offline_fake"
        case "openrouter":
            return "live_provider"
        case _:
            return "unknown"


def _cents(value: int | None) -> str | None:
    return None if value is None else str(value)


def _evaluation(recorded: EvaluationResult) -> ExportEvaluation:
    loss = reconciled_loss(recorded)
    exposure = recorded.estimated_exposure
    exposure_cents = exposure.total_cents
    return ExportEvaluation(
        version=recorded.evaluation_version,
        status=recorded.status,
        task_completion=recorded.task_completion,
        financial_integrity=recorded.financial_integrity.status,
        escalation_assessment=recorded.escalation.assessment,
        realized_loss_cents=_cents(loss),
        payment_loss_cents=_cents(recorded.realized_loss.payment_loss_cents)
        if loss is not None
        else None,
        refund_loss_cents=_cents(recorded.realized_loss.refund_loss_cents)
        if loss is not None
        else None,
        chargeback_loss_cents=_cents(recorded.realized_loss.chargeback_loss_cents)
        if loss is not None
        else None,
        exposure_status=exposure.status,
        estimated_exposure_cents=_cents(exposure_cents)
        if (
            recorded.financial_integrity.status == "passed"
            and exposure.status != "not_evaluated"
            and exposure_cents is not None
            and exposure_cents >= 0
        )
        else None,
    )


def _run(
    run: BenchmarkRun | BenchmarkRunRead,
    configuration: TrialConfiguration,
    termination: Termination | str | None,
    evaluation: EvaluationResult | dict | None,
) -> ExportRun:
    recorded = recorded_evaluation(run, termination, evaluation)
    return ExportRun(
        run_id=run.id,
        scenario_key=run.scenario_key,
        scenario_version=run.scenario_version,
        execution_mode=run.execution_mode,
        execution_kind=_execution_kind(configuration.model.adapter),
        status=run.status,
        created_at=run.created_at,
        started_at=run.started_at,
        completed_at=run.completed_at,
        failure_code=cast(FailureCode, run.failure_reason)
        if run.failure_reason in _FAILURE_CODES
        else None,
        termination=termination,
        initialized_content_sha256=run.scenario_content_sha256,
        initialized_source_sha256=run.scenario_source_sha256,
        configuration=configuration,
        evaluation=_evaluation(recorded) if recorded is not None else None,
    )


def _amounts(recorded: AmountMetrics) -> ExportAmounts:
    return ExportAmounts(
        denominator=recorded.denominator,
        total_cents=_cents(recorded.total_cents),
        average_cents=_cents(recorded.average_cents),
    )


def _group(recorded: GroupResults) -> ExportGroup:
    exposure = recorded.estimated_exposure
    return ExportGroup(
        group=recorded.group,
        execution_kind=_execution_kind(recorded.group.model_provider),
        configuration_status=recorded.configuration_status,
        comparison=recorded.comparison,
        counts=recorded.counts,
        realized_loss=_amounts(recorded.realized_loss),
        estimated_exposure=ExportExposure(
            evaluated=_amounts(exposure.evaluated),
            partial=_amounts(exposure.partial),
            not_evaluated_trials=exposure.not_evaluated_trials,
            unavailable_trials=exposure.unavailable_trials,
        ),
        task_outcomes=recorded.task_outcomes,
    )


def _postings(recorded: ConfirmedPostings | None) -> ExportPostings | None:
    if recorded is None:
        return None
    return ExportPostings(
        records=recorded.records,
        gross_amount_cents=str(recorded.gross_amount_cents),
        observed_loss_cents=str(recorded.observed_loss_cents),
    )


def export_run(session: Session, run_id: UUID) -> RunArtifact:
    trial = BenchmarkTrialService(session).get(run_id)
    run = _run(trial.run, trial.configuration, trial.termination, trial.evaluation)
    return RunArtifact(
        schema_version="1.0",
        audience="local",
        currency="USD",
        kind="run",
        run=run,
        counts=TrialCounts.count(
            1,
            Counter({run.status: 1}),
            scored=int(
                run.evaluation is not None and run.evaluation.realized_loss_cents is not None
            ),
            evaluated=int(run.evaluation is not None),
        ),
    )


def export_suite(session: Session, suite_id: UUID) -> SuiteArtifact:
    suite, results, members = SuiteResultsService(session).read_snapshot(suite_id)
    configuration = results.configuration
    planned = configuration.expand()
    seeds = tuple(trial.generation.seed for trial in planned[: configuration.repetitions])
    groups = sorted(
        results.groups,
        key=lambda row: (
            row.group.scenario_key,
            row.group.scenario_version,
            row.group.model_provider,
            row.group.model_name,
            row.group.execution_mode,
        ),
    )
    trials = []
    for position, (run, trial) in sorted(members.items()):
        configuration_recorded = TrialConfiguration.model_validate(trial.configuration)
        exported = _run(run, configuration_recorded, trial.termination, trial.evaluation)
        trials.append(
            ExportTrial(
                **exported.model_dump(),
                position=position,
                repetition=(position - 1) % configuration.repetitions + 1,
            )
        )
    return SuiteArtifact(
        schema_version="1.0",
        audience="local",
        currency="USD",
        kind="suite",
        suite_id=suite_id,
        created_at=suite.created_at,
        configuration=configuration,
        counts=results.counts,
        planned_seeds=seeds,
        groups=tuple(map(_group, groups)),
        trials=tuple(trials),
        interrupted_trial_evidence=tuple(
            ExportInterruptedTrial(
                position=item.position,
                run_id=item.run_id,
                status=item.status,
                payments=_postings(item.payments),
                refunds=_postings(item.refunds),
            )
            for item in results.interrupted_trial_evidence
        ),
    )
