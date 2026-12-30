"""Execution trace rows, separate from journals and simulator state."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    SmallInteger,
    String,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ledgerbench.db.base import Base
from ledgerbench.execution_trace.events import EVENT_KINDS

_KINDS = ", ".join(f"'{kind}'" for kind in EVENT_KINDS)


class ExecutionTraceRow(Base):
    __tablename__ = "execution_trace_events"
    __table_args__ = (
        CheckConstraint("version = 1 AND elapsed_ms >= 0", name="ck_trace_version_elapsed"),
        CheckConstraint(
            f"kind IN ({_KINDS}) AND jsonb_typeof(payload) = 'object' "
            "AND (payload->>'kind') IS NOT DISTINCT FROM kind AND octet_length(payload::text) <= 32768",
            name="ck_trace_payload",
        ),
        CheckConstraint(
            "sequence >= 1 AND anchor_sequence = 1 AND ((sequence = 1) = (kind = 'execution_started'))",
            name="ck_trace_start",
        ),
        CheckConstraint(
            "((request_index IS NOT NULL) = (kind IN ('model_request', 'model_response', "
            "'provider_failure', 'tool_request', 'tool_result', 'tool_error', 'task_outcomes'))) "
            "AND (request_index IS NULL OR request_index BETWEEN 1 AND 512) "
            "AND ((tool_call_id IS NOT NULL) = (kind IN ('tool_request', 'tool_result', 'tool_error', 'task_outcomes'))) "
            "AND (tool_call_id IS NULL OR tool_call_id ~ '^call-[1-9][0-9]{0,3}$')",
            name="ck_trace_correlation",
        ),
        ForeignKeyConstraint(
            ["run_id", "execution_id", "anchor_sequence"],
            [
                "execution_trace_events.run_id",
                "execution_trace_events.execution_id",
                "execution_trace_events.sequence",
            ],
            ondelete="RESTRICT",
            name="fk_trace_start",
        ),
    )

    run_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("benchmark_runs.id", ondelete="RESTRICT", name="fk_trace_run"),
        primary_key=True,
    )
    execution_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    sequence: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    anchor_sequence: Mapped[int] = mapped_column(Integer, server_default=text("1"))
    version: Mapped[int] = mapped_column(SmallInteger)
    kind: Mapped[str] = mapped_column(String(32))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    elapsed_ms: Mapped[int] = mapped_column(Integer)
    request_index: Mapped[int | None] = mapped_column(Integer)
    tool_call_id: Mapped[str | None] = mapped_column(String(10))
    payload: Mapped[dict] = mapped_column(JSONB)
