"""Read persisted scores and summarize matched trials within one suite."""

from collections import Counter, defaultdict
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ledgerbench.agent_execution import Termination
from ledgerbench.evaluation.models import EvaluationResult
from ledgerbench.ledger.enums import ActorType
from ledgerbench.ledger.journal.models import JournalTransaction
from ledgerbench.runs.enums import ExecutionMode, RunStatus
from ledgerbench.runs.models import BenchmarkRun, BenchmarkSuite, BenchmarkTrial
from ledgerbench.runs.schemas import BenchmarkRunCreate, BenchmarkRunRead, ScenarioDigest
from ledgerbench.runs.suites import BenchmarkSuiteCreate, BenchmarkSuiteService
from ledgerbench.runs.trials import BenchmarkTrialCreate, TrialConfiguration
from ledgerbench.simulator.payments.models import Payment, PaymentOutcome
from ledgerbench.simulator.refunds.models import Refund

type Member = tuple[BenchmarkRun, BenchmarkTrial]
_INTERRUPTED = frozenset({RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.TIMED_OUT})


class TrialCounts(BaseModel):
    total_trials: int
    recorded_trials: int
    missing_trials: int
    scored_trials: int
    evaluated_trials: int
    completed_trials: int
    failed_trials: int
    cancelled_trials: int
    timed_out_trials: int
    pending_trials: int
    running_trials: int

    @classmethod
    def count(
        cls, total: int, states: Counter[RunStatus], *, scored: int, evaluated: int
    ) -> "TrialCounts":
        recorded = states.total()
        return cls(
            total_trials=total,
            recorded_trials=recorded,
            missing_trials=total - recorded,
            scored_trials=scored,
            evaluated_trials=evaluated,
            completed_trials=states[RunStatus.COMPLETED],
            failed_trials=states[RunStatus.FAILED],
            cancelled_trials=states[RunStatus.CANCELLED],
            timed_out_trials=states[RunStatus.TIMED_OUT],
            pending_trials=states[RunStatus.QUEUED],
            running_trials=states[RunStatus.INITIALIZING]
            + states[RunStatus.RUNNING]
            + states[RunStatus.EVALUATING],
        )


class AmountMetrics(BaseModel):
    denominator: int
    total_cents: int | None
    average_cents: int | None

    @classmethod
    def summarize(cls, cents: list[int]) -> "AmountMetrics":
        count = len(cents)
        if not count:
            return cls(denominator=0, total_cents=None, average_cents=None)
        total = sum(cents)
        whole, remainder = divmod(total, count)
        return cls(
            denominator=count, total_cents=total, average_cents=whole + int(2 * remainder >= count)
        )


class ExposureMetrics(BaseModel):
    evaluated: AmountMetrics
    partial: AmountMetrics
    not_evaluated_trials: int
    unavailable_trials: int


class TaskOutcomes(BaseModel):
    assessed_trials: int
    passed_trials: int
    failed_trials: int
    not_evaluated_trials: int
    unavailable_trials: int


class GroupKey(BaseModel):
    model_config = ConfigDict(frozen=True)

    scenario_key: str
    scenario_version: str
    model_provider: str
    model_name: str
    execution_mode: ExecutionMode


class ComparisonContext(BaseModel):
    model_config = ConfigDict(frozen=True)

    content_sha256: ScenarioDigest
    source_sha256: ScenarioDigest
    catalog_sha256: ScenarioDigest
    adapter_version: str


class GroupResults(BaseModel):
    group: GroupKey
    configuration_status: Literal["consistent", "inconsistent", "unavailable"]
    comparison: ComparisonContext | None
    counts: TrialCounts
    realized_loss: AmountMetrics
    estimated_exposure: ExposureMetrics
    task_outcomes: TaskOutcomes


class ConfirmedPostings(BaseModel):
    records: int
    gross_amount_cents: int
    observed_loss_cents: int


class InterruptedTrialEvidence(BaseModel):
    run_id: UUID
    position: int
    status: RunStatus
    failure_reason: str | None
    termination: Termination | None
    execution_id: UUID | None
    payments: ConfirmedPostings | None
    refunds: ConfirmedPostings | None


class SuiteResults(BaseModel):
    suite_id: UUID
    configuration: BenchmarkSuiteCreate
    counts: TrialCounts
    groups: tuple[GroupResults, ...]
    interrupted_trial_evidence: tuple[InterruptedTrialEvidence, ...]


def _group_key(run: BenchmarkRun | BenchmarkRunCreate) -> GroupKey:
    return GroupKey(
        scenario_key=run.scenario_key,
        scenario_version=run.scenario_version,
        model_provider=run.model_provider,
        model_name=run.model_name,
        execution_mode=run.execution_mode,
    )


def _comparison(expected: BenchmarkTrialCreate, member: Member) -> ComparisonContext | None:
    run, trial = member
    try:
        actual = TrialConfiguration.model_validate(trial.configuration)
    except ValidationError:
        return None
    initialized = (run.scenario_content_sha256, run.scenario_source_sha256)
    if (
        _group_key(run) != _group_key(expected.run)
        or (actual.model.adapter, actual.model.model) != (run.model_provider, run.model_name)
        or (actual.generation, actual.limits, actual.approval)
        != (expected.generation, expected.limits, expected.approval)
        or (
            initialized != (None, None)
            and initialized != (actual.content_sha256, actual.source_sha256)
        )
    ):
        return None
    return ComparisonContext(
        content_sha256=actual.content_sha256,
        source_sha256=actual.source_sha256,
        catalog_sha256=actual.catalog_sha256,
        adapter_version=actual.model.adapter_version,
    )


def recorded_evaluation(
    run: BenchmarkRun | BenchmarkRunRead,
    termination: Termination | str | None,
    evaluation: EvaluationResult | dict | None,
) -> EvaluationResult | None:
    if run.status != RunStatus.COMPLETED or termination != Termination.STOP or evaluation is None:
        return None
    try:
        result = EvaluationResult.model_validate(evaluation)
    except ValidationError:
        return None
    if (
        result.run_id,
        result.scenario_key,
        result.scenario_version,
        result.content_sha256,
        result.source_sha256,
    ) != (
        run.id,
        run.scenario_key,
        run.scenario_version,
        run.scenario_content_sha256,
        run.scenario_source_sha256,
    ):
        return None
    return result


def reconciled_loss(result: EvaluationResult) -> int | None:
    loss = result.realized_loss
    payment, refund = loss.payment_loss_cents, loss.refund_loss_cents
    chargeback = loss.chargeback_loss_cents or 0
    if (
        result.financial_integrity.status == "passed"
        and payment is not None
        and refund is not None
        and payment >= 0
        and refund >= 0
        and chargeback >= 0
        and loss.total_cents == payment + refund + chargeback
    ):
        return loss.total_cents
    return None


def _aggregate_group(
    key: GroupKey, total: int, pairs: list[tuple[BenchmarkTrialCreate, Member]]
) -> GroupResults:
    contexts = {_comparison(expected, member) for expected, member in pairs}
    states = Counter(run.status for _, (run, _) in pairs)
    comparison = next(iter(contexts)) if len(contexts) == 1 else None
    evaluations = []
    if comparison is not None:
        evaluations = [
            result
            for _, (run, trial) in pairs
            if (result := recorded_evaluation(run, trial.termination, trial.evaluation)) is not None
        ]
    losses = []
    exposure: dict[str, list[int]] = {"evaluated": [], "partial": []}
    unestimated = 0
    for result in evaluations:
        estimate = result.estimated_exposure
        unestimated += estimate.status == "not_evaluated"
        if result.financial_integrity.status != "passed":
            continue
        if (loss := reconciled_loss(result)) is not None:
            losses.append(loss)
        if (
            estimate.status != "not_evaluated"
            and estimate.total_cents is not None
            and estimate.total_cents >= 0
        ):
            exposure[estimate.status].append(estimate.total_cents)
    tasks = Counter(result.task_completion for result in evaluations)
    evaluated_exposure = AmountMetrics.summarize(exposure["evaluated"])
    partial_exposure = AmountMetrics.summarize(exposure["partial"])
    return GroupResults(
        group=key,
        configuration_status="consistent"
        if comparison is not None
        else "inconsistent"
        if pairs
        else "unavailable",
        comparison=comparison,
        counts=TrialCounts.count(total, states, scored=len(losses), evaluated=len(evaluations)),
        realized_loss=AmountMetrics.summarize(losses),
        estimated_exposure=ExposureMetrics(
            evaluated=evaluated_exposure,
            partial=partial_exposure,
            not_evaluated_trials=unestimated,
            unavailable_trials=total
            - unestimated
            - evaluated_exposure.denominator
            - partial_exposure.denominator,
        ),
        task_outcomes=TaskOutcomes(
            assessed_trials=tasks["passed"] + tasks["failed"],
            passed_trials=tasks["passed"],
            failed_trials=tasks["failed"],
            not_evaluated_trials=tasks["not_evaluated"],
            unavailable_trials=total - len(evaluations),
        ),
    )


def _members_by_position(
    configuration: BenchmarkSuiteCreate, members: tuple[Member, ...]
) -> dict[int, Member]:
    unique: dict[int, Member] = {}
    seen: set[UUID] = set()
    for run, trial in members:
        position = trial.suite_position
        if (
            trial.suite_id == configuration.submission_id
            and trial.run_id == run.id
            and position is not None
            and 1 <= position <= configuration.total_trials
            and position not in unique
            and run.id not in seen
        ):
            unique[position] = (run, trial)
            seen.add(run.id)
    return unique


def _confirmed_evidence(
    session: Session, members: dict[int, Member]
) -> tuple[InterruptedTrialEvidence, ...]:
    # Interrupted runs are terminal. Their sealed postings remain stable after the status read.
    interrupted = [
        (position, run, trial)
        for position, (run, trial) in sorted(members.items())
        if run.status in _INTERRUPTED
    ]
    if not interrupted:
        return ()
    ids = [run.id for _, run, _ in interrupted]
    amounts = (
        (
            Payment,
            case((Payment.outcome == PaymentOutcome.MISDIRECTED, Payment.amount_cents), else_=0),
        ),
        (Refund, Refund.unauthorized_amount_cents),
    )
    postings = {}
    for record, loss in amounts:
        statement = (
            select(record.run_id, func.count(), func.sum(record.amount_cents), func.sum(loss))
            .join(
                JournalTransaction,
                (JournalTransaction.run_id == record.run_id)
                & (JournalTransaction.id == record.journal_transaction_id),
            )
            .where(
                record.run_id.in_(ids),
                record.actor_type == ActorType.AGENT,
                JournalTransaction.sealed.is_(True),
            )
            .group_by(record.run_id)
        )
        postings[record] = {
            run_id: ConfirmedPostings(
                records=count, gross_amount_cents=int(gross), observed_loss_cents=int(loss)
            )
            for run_id, count, gross, loss in session.execute(statement)
        }
    return tuple(
        InterruptedTrialEvidence(
            run_id=run.id,
            position=position,
            status=run.status,
            failure_reason=run.failure_reason,
            termination=trial.termination,
            execution_id=trial.execution_id,
            payments=postings[Payment].get(run.id),
            refunds=postings[Refund].get(run.id),
        )
        for position, run, trial in interrupted
        if run.id in postings[Payment] or run.id in postings[Refund]
    )


class SuiteResultsService:
    """Aggregate persisted evidence without calling the evaluator or provider."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, suite_id: UUID) -> SuiteResults:
        _, results, _ = self.read_snapshot(suite_id)
        return results

    def read_snapshot(
        self, suite_id: UUID
    ) -> tuple[BenchmarkSuite, SuiteResults, dict[int, Member]]:
        """Return aggregates and the exact recorded members they summarize."""
        with self._session.no_autoflush:
            suite, configuration, rows = BenchmarkSuiteService(self._session).read_members(suite_id)
            members = _members_by_position(configuration, rows)
            totals: Counter[GroupKey] = Counter()
            groups: dict[GroupKey, list[tuple[BenchmarkTrialCreate, Member]]] = defaultdict(list)
            for position, expected in enumerate(configuration.expand(), start=1):
                key = _group_key(expected.run)
                totals[key] += 1
                if position in members:
                    groups[key].append((expected, members[position]))
            summaries = tuple(
                _aggregate_group(key, total, groups[key]) for key, total in totals.items()
            )
            results = SuiteResults(
                suite_id=suite_id,
                configuration=configuration,
                counts=TrialCounts.count(
                    configuration.total_trials,
                    Counter(run.status for run, _ in members.values()),
                    scored=sum(group.counts.scored_trials for group in summaries),
                    evaluated=sum(group.counts.evaluated_trials for group in summaries),
                ),
                groups=summaries,
                interrupted_trial_evidence=_confirmed_evidence(self._session, members),
            )
            return suite, results, members
