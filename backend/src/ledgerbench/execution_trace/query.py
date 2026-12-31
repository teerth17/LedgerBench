"""Read trace events by run and execution with bounded keyset pagination."""

from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session, aliased, sessionmaker

from ledgerbench.execution_trace.events import RecordedEvent, TraceEvent, TraceStatus
from ledgerbench.execution_trace.models import ExecutionTraceRow as Row


@dataclass(frozen=True, slots=True)
class TraceSummary:
    status: TraceStatus
    event_count: int
    unresolved_calls: int
    termination: str | None


class ExecutionTraceQuery:
    def __init__(self, sessions: sessionmaker[Session] | Session) -> None:
        """Use independent reads by default, or borrow a caller-owned snapshot."""
        self._sessions = sessions

    def _read_session(self) -> AbstractContextManager[Session]:
        return (
            nullcontext(self._sessions) if isinstance(self._sessions, Session) else self._sessions()
        )

    def attempts(
        self, run_id: UUID, *, after: UUID | None = None, limit: int = 100
    ) -> tuple[UUID, ...]:
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("Invalid trace pagination")
        query = select(Row.execution_id).where(Row.run_id == run_id, Row.sequence == 1)
        if after is not None:
            query = query.where(Row.execution_id > after)
        with self._read_session() as session:
            return tuple(session.scalars(query.order_by(Row.execution_id).limit(limit)))

    def page(
        self, run_id: UUID, execution_id: UUID, *, after: int = 0, limit: int = 100
    ) -> tuple[RecordedEvent, ...]:
        if type(after) is not int or type(limit) is not int or after < 0 or not 1 <= limit <= 200:
            raise ValueError("Invalid trace pagination")
        with self._read_session() as session:
            rows = session.scalars(
                select(Row)
                .where(Row.run_id == run_id, Row.execution_id == execution_id, Row.sequence > after)
                .order_by(Row.sequence)
                .limit(limit)
            )
            return tuple(
                RecordedEvent(
                    sequence=row.sequence,
                    event=TraceEvent(
                        version=row.version,
                        run_id=row.run_id,
                        execution_id=row.execution_id,
                        occurred_at=row.occurred_at,
                        elapsed_ms=row.elapsed_ms,
                        request_index=row.request_index,
                        tool_call_id=row.tool_call_id,
                        payload=row.payload,
                    ),
                )
                for row in rows
            )

    def summary(self, run_id: UUID, execution_id: UUID) -> TraceSummary:
        request = aliased(Row)
        result = aliased(Row)
        resolved = (
            select(1)
            .where(
                result.run_id == request.run_id,
                result.execution_id == request.execution_id,
                result.tool_call_id == request.tool_call_id,
                result.kind.in_(("tool_result", "tool_error")),
            )
            .exists()
        )
        pending_calls = (
            select(func.count(distinct(request.tool_call_id)))
            .where(
                request.run_id == run_id,
                request.execution_id == execution_id,
                request.kind == "tool_request",
                ~resolved,
            )
            .scalar_subquery()
        )
        with self._read_session() as session:
            count, pending, reason, unknown = session.execute(
                select(
                    func.count(),
                    pending_calls,
                    func.max(Row.payload["reason"].as_string()).filter(
                        Row.kind == "execution_finished"
                    ),
                    func.count().filter(
                        Row.kind == "tool_error", Row.payload["outcome"].as_string() == "unknown"
                    ),
                ).where(Row.run_id == run_id, Row.execution_id == execution_id)
            ).one()
        if not count:
            status = TraceStatus.EMPTY
        elif unknown:
            status = TraceStatus.UNCERTAIN
        elif reason is None or pending:
            status = TraceStatus.INCOMPLETE
        else:
            status = TraceStatus.COMPLETE
        return TraceSummary(status, count, pending, reason)
