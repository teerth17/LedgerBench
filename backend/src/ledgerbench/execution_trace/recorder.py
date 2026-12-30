"""Narrow append interface and transaction-aware PostgreSQL implementation."""

from collections.abc import Sequence
from threading import Lock
from typing import Protocol, runtime_checkable
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from ledgerbench.execution_trace.events import RecordedEvent, TraceEvent
from ledgerbench.execution_trace.models import ExecutionTraceRow
from ledgerbench.runs.models import BenchmarkRun


class TraceRecordingError(RuntimeError):
    def __init__(self) -> None:
        super().__init__("Execution trace recording failed.")


class TraceRecorder(Protocol):
    def append(self, *events: TraceEvent) -> None: ...


@runtime_checkable
class AtomicTraceRecorder(TraceRecorder, Protocol):
    def append_atomic(self, session: Session, *events: TraceEvent) -> None: ...


def _batch(events: Sequence[TraceEvent]) -> tuple[TraceEvent, ...]:
    snapshots = tuple(TraceEvent.model_validate(event) for event in events)
    if not snapshots or len(snapshots) > 8:
        raise TraceRecordingError()
    first = snapshots[0]
    if any(
        (event.run_id, event.execution_id) != (first.run_id, first.execution_id)
        for event in snapshots
    ):
        raise TraceRecordingError()
    return snapshots


def _check_order(previous: str | None, events: tuple[TraceEvent, ...]) -> None:
    for event in events:
        kind = event.payload.kind
        if previous == "execution_finished" or (
            (previous is None) != (kind == "execution_started")
        ):
            raise TraceRecordingError()
        previous = kind


class InMemoryTraceRecorder:
    def __init__(self) -> None:
        self._lock = Lock()
        self._attempts: dict[tuple[UUID, UUID], list[RecordedEvent]] = {}

    def append(self, *events: TraceEvent) -> None:
        batch = _batch(events)
        first = batch[0]
        with self._lock:
            rows = self._attempts.get((first.run_id, first.execution_id), [])
            _check_order(rows[-1].event.payload.kind if rows else None, batch)
            rows.extend(
                RecordedEvent(sequence=index, event=event)
                for index, event in enumerate(batch, len(rows) + 1)
            )
            self._attempts[first.run_id, first.execution_id] = rows

    def events(self, run_id: UUID, execution_id: UUID) -> tuple[RecordedEvent, ...]:
        with self._lock:
            return tuple(
                RecordedEvent.model_validate(row)
                for row in self._attempts.get((run_id, execution_id), ())
            )


class PostgresTraceRecorder:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def append(self, *events: TraceEvent) -> None:
        try:
            with self._sessions.begin() as session:
                session.execute(text("SET LOCAL statement_timeout = '5s'"))
                self.append_atomic(session, *events)
        except Exception:
            pass
        else:
            return
        raise TraceRecordingError()

    def append_atomic(self, session: Session, *events: TraceEvent) -> None:
        try:
            if (
                session.get_bind() is not self._sessions.kw.get("bind")
                or not session.in_transaction()
            ):
                raise TraceRecordingError()
            self._append(session, _batch(events))
        except Exception:
            pass
        else:
            return
        raise TraceRecordingError()

    @staticmethod
    def _append(session: Session, batch: tuple[TraceEvent, ...]) -> None:
        first = batch[0]
        # Match the gateway's run-first lock order before allocating a sequence.
        # The foreign key would otherwise take this lock after the advisory lock.
        run = session.scalar(
            select(BenchmarkRun.id)
            .where(BenchmarkRun.id == first.run_id)
            .with_for_update(read=True, key_share=True)
        )
        if run is None:
            raise TraceRecordingError()
        session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:scope, 0))"),
            {"scope": f"ledgerbench-trace:{first.run_id}:{first.execution_id}"},
        )
        last = session.execute(
            select(ExecutionTraceRow.sequence, ExecutionTraceRow.kind)
            .where(
                ExecutionTraceRow.run_id == first.run_id,
                ExecutionTraceRow.execution_id == first.execution_id,
            )
            .order_by(ExecutionTraceRow.sequence.desc())
            .limit(1)
        ).one_or_none()
        _check_order(last.kind if last is not None else None, batch)
        sequence = last.sequence + 1 if last is not None else 1
        session.add_all(
            ExecutionTraceRow(
                sequence=index,
                kind=event.payload.kind,
                **event.model_dump(mode="python", exclude={"payload"}),
                payload=event.payload.model_dump(mode="json"),
            )
            for index, event in enumerate(batch, sequence)
        )
        session.flush()
