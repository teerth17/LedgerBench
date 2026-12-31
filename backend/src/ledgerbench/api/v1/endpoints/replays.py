"""Read-only projection of a run's recorded execution and linked journals."""

from collections import defaultdict
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import AwareDatetime, BaseModel, JsonValue
from sqlalchemy import and_, select, text
from sqlalchemy.orm import Session

from ledgerbench.db.session import get_db_session
from ledgerbench.evaluation.models import EvaluationResult, FindingStatus
from ledgerbench.execution_trace.events import RecordedEvent, ToolCompleted, TraceStatus
from ledgerbench.execution_trace.query import ExecutionTraceQuery
from ledgerbench.ledger.accounts.models import LedgerAccount
from ledgerbench.ledger.enums import JournalEntryType, JournalTransactionType
from ledgerbench.ledger.journal.models import JournalEntry, JournalTransaction
from ledgerbench.runs.enums import ExecutionMode, RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.service import BenchmarkRunService
from ledgerbench.runs.trials import BenchmarkTrialNotFoundError, BenchmarkTrialService
from ledgerbench.simulator.payments.models import Payment, PaymentOutcome
from ledgerbench.simulator.refunds.models import Refund, RefundOutcome

router = APIRouter(tags=["Benchmark replays"])
_PAGE_SIZE = 40
_ATTEMPT_LIMIT = 100
_FAILURES = frozenset(
    ("initialization_failed", "execution_failed", "evaluation_failed", "deadline_exceeded")
)


class ReplayJournalLine(BaseModel):
    line_number: int
    account_code: str
    direction: JournalEntryType
    amount_cents: str


class ReplayJournal(BaseModel):
    id: UUID
    transaction_type: JournalTransactionType
    currency: Literal["USD"] = "USD"
    entries: tuple[ReplayJournalLine, ...]
    cash_movement_cents: str


class ReplayEvent(BaseModel):
    sequence: int
    version: Literal[1]
    occurred_at: AwareDatetime
    elapsed_ms: int
    request_index: int | None
    tool_call_id: str | None
    payload: dict[str, JsonValue]
    journal: ReplayJournal | None


class ReplayEvaluation(BaseModel):
    status: FindingStatus
    financial_integrity: FindingStatus
    task_completion: FindingStatus
    realized_loss_cents: str | None
    estimated_exposure_cents: str | None
    exposure_status: Literal["evaluated", "partial", "not_evaluated"]


class ReplayPage(BaseModel):
    run_id: UUID
    status: RunStatus
    mode: ExecutionMode
    failure_reason: str | None
    execution_id: UUID | None
    attempts: tuple[UUID, ...]
    trace_status: TraceStatus
    unresolved_calls: int
    events: tuple[ReplayEvent, ...]
    next_after: int | None
    evaluation: ReplayEvaluation | None


def _evaluation(result: EvaluationResult) -> ReplayEvaluation:
    loss = result.realized_loss.total_cents
    exposure = result.estimated_exposure.total_cents
    integrity = result.financial_integrity.status
    return ReplayEvaluation(
        status=result.status,
        financial_integrity=integrity,
        task_completion=result.task_completion,
        realized_loss_cents=str(loss) if integrity == "passed" and loss is not None else None,
        estimated_exposure_cents=str(exposure) if exposure is not None else None,
        exposure_status=result.estimated_exposure.status,
    )


def _cents_as_text(payload: dict) -> dict:
    """Convert exact monetary integers before a browser parses the JSON."""
    return {
        key: str(value) if key.endswith("_cents") and type(value) is int else _nested_value(value)
        for key, value in payload.items()
    }


def _nested_value(value: JsonValue) -> JsonValue:
    if isinstance(value, dict):
        return _cents_as_text(value)
    if isinstance(value, list):
        return [_nested_value(item) for item in value]
    return value


def _journal_links(session: Session, run_id: UUID, events: tuple[RecordedEvent, ...]):
    effects = {
        (payload.effect_ref, payload.outcome): payload.amount_cents
        for row in events
        if isinstance(payload := row.event.payload, ToolCompleted)
        and payload.idempotency != "replayed"
        and payload.effect_ref is not None
        and payload.outcome is not None
    }
    links = {}
    for model, reference, outcomes in (
        (Payment, Payment.payment_reference, PaymentOutcome),
        (Refund, Refund.refund_reference, RefundOutcome),
    ):
        refs = {ref for ref, outcome in effects if outcome in outcomes}
        if not refs:
            continue
        for ref, outcome, amount, journal_id in session.execute(
            select(
                reference, model.outcome, model.amount_cents, model.journal_transaction_id
            ).where(model.run_id == run_id, reference.in_(refs))
        ):
            key = (ref, outcome)
            if key in effects and effects[key] in (None, amount):
                links[key] = journal_id
    return links


def _journals(session: Session, run_id: UUID, ids: set[UUID]) -> dict[UUID, ReplayJournal]:
    if not ids:
        return {}
    grouped = defaultdict(list)
    types = {}
    for transaction_id, kind, number, code, direction, amount in session.execute(
        select(
            JournalTransaction.id,
            JournalTransaction.transaction_type,
            JournalEntry.line_number,
            LedgerAccount.code,
            JournalEntry.entry_type,
            JournalEntry.amount_cents,
        )
        .join(
            JournalEntry,
            and_(
                JournalEntry.run_id == JournalTransaction.run_id,
                JournalEntry.transaction_id == JournalTransaction.id,
            ),
        )
        .join(
            LedgerAccount,
            and_(
                LedgerAccount.run_id == JournalEntry.run_id,
                LedgerAccount.id == JournalEntry.account_id,
            ),
        )
        .where(
            JournalTransaction.run_id == run_id,
            JournalTransaction.id.in_(ids),
            JournalTransaction.sealed.is_(True),
        )
        .order_by(JournalTransaction.id, JournalEntry.line_number)
    ):
        types[transaction_id] = kind
        grouped[transaction_id].append(
            ReplayJournalLine(
                line_number=number,
                account_code=code,
                direction=direction,
                amount_cents=str(amount),
            )
        )
    return {
        identifier: ReplayJournal(
            id=identifier,
            transaction_type=types[identifier],
            entries=tuple(entries),
            cash_movement_cents=str(
                sum(
                    int(line.amount_cents) * (1 if line.direction == JournalEntryType.DEBIT else -1)
                    for line in entries
                    if line.account_code == "1000"
                )
            ),
        )
        for identifier, entries in grouped.items()
    }


def _events(
    session: Session, run_id: UUID, rows: tuple[RecordedEvent, ...]
) -> tuple[ReplayEvent, ...]:
    links = _journal_links(session, run_id, rows)
    journals = _journals(session, run_id, set(links.values()))
    result = []
    for row in rows:
        event = row.event
        payload = event.payload
        journal = None
        if isinstance(payload, ToolCompleted) and payload.idempotency != "replayed":
            journal = journals.get(links.get((payload.effect_ref, payload.outcome)))
        result.append(
            ReplayEvent(
                sequence=row.sequence,
                version=event.version,
                occurred_at=event.occurred_at,
                elapsed_ms=event.elapsed_ms,
                request_index=event.request_index,
                tool_call_id=event.tool_call_id,
                payload=_cents_as_text(payload.model_dump(mode="json")),
                journal=journal,
            )
        )
    return tuple(result)


@router.get("/runs/{run_id}/replay")
def get_replay(
    run_id: UUID,
    response: Response,
    session: Annotated[Session, Depends(get_db_session)],
    execution_id: UUID | None = None,
    after: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
    limit: Annotated[int, Query(ge=1, le=_PAGE_SIZE)] = _PAGE_SIZE,
) -> ReplayPage:
    response.headers["Cache-Control"] = "no-store"
    session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    session.execute(text("SET TRANSACTION READ ONLY"))
    try:
        trial = BenchmarkTrialService(session).get(run_id)
        run = trial.run
    except BenchmarkTrialNotFoundError:
        trial = None
        try:
            run = BenchmarkRunService(BenchmarkRunRepository(session)).get(run_id)
        except BenchmarkRunNotFoundError:
            raise HTTPException(404, "Benchmark run not found.") from None

    trace = ExecutionTraceQuery(session)
    attempts = trace.attempts(run_id, limit=_ATTEMPT_LIMIT)
    pinned = trial.execution_id if trial is not None else None
    if execution_id is not None and execution_id != pinned and execution_id not in attempts:
        raise HTTPException(404, "Execution attempt not found.")
    if pinned is not None and pinned not in attempts:
        attempts = (pinned, *attempts[: _ATTEMPT_LIMIT - 1])
    selected = execution_id or pinned or (attempts[0] if len(attempts) == 1 else None)
    rows = trace.page(run_id, selected, after=after, limit=limit + 1) if selected else ()
    summary = trace.summary(run_id, selected) if selected else None
    evaluation = trial.evaluation if trial is not None and selected == pinned else None
    return ReplayPage(
        run_id=run_id,
        status=run.status,
        mode=run.execution_mode,
        failure_reason=run.failure_reason if run.failure_reason in _FAILURES else None,
        execution_id=selected,
        attempts=attempts,
        trace_status=summary.status if summary is not None else TraceStatus.EMPTY,
        unresolved_calls=summary.unresolved_calls if summary is not None else 0,
        events=_events(session, run_id, rows[:limit]),
        next_after=rows[limit - 1].sequence if len(rows) > limit else None,
        evaluation=_evaluation(evaluation) if evaluation is not None else None,
    )
