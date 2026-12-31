"""SQLAlchemy persistence model for a benchmark execution."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ledgerbench.db.base import POSTGRES_WHITESPACE, Base
from ledgerbench.runs.enums import ExecutionMode, RunStatus

MAX_SUITE_TRIALS = 32


class BenchmarkRun(Base):
    """An independent execution of a scenario and model configuration."""

    __tablename__ = "benchmark_runs"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_benchmark_runs"),
        CheckConstraint(
            f"btrim(scenario_key, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_benchmark_runs_scenario_key_nonblank",
        ),
        CheckConstraint(
            f"btrim(scenario_version, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_benchmark_runs_scenario_version_nonblank",
        ),
        CheckConstraint(
            f"btrim(model_provider, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_benchmark_runs_model_provider_nonblank",
        ),
        CheckConstraint(
            f"btrim(model_name, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_benchmark_runs_model_name_nonblank",
        ),
        CheckConstraint(
            "(status = 'queued' AND started_at IS NULL) OR status = 'cancelled' OR (status "
            "NOT IN ('queued', 'cancelled') AND started_at IS NOT NULL)",
            name="ck_benchmark_runs_started_at_by_status",
        ),
        CheckConstraint(
            "(status IN ('completed', 'failed', 'cancelled', 'timed_out')) = (completed_at IS "
            "NOT NULL)",
            name="ck_benchmark_runs_completed_at_by_status",
        ),
        CheckConstraint(
            "(started_at IS NULL OR started_at >= created_at) AND (completed_at IS NULL OR "
            "completed_at >= created_at) AND (started_at IS NULL OR completed_at IS NULL OR "
            "completed_at >= started_at)",
            name="ck_benchmark_runs_timestamp_order",
        ),
        CheckConstraint(
            "CASE WHEN status = 'failed' THEN failure_reason IS NOT NULL AND failure_reason "
            "IN ('initialization_failed', 'execution_failed', 'evaluation_failed') WHEN "
            "status = 'timed_out' THEN failure_reason IS NOT NULL AND failure_reason = "
            "'deadline_exceeded' ELSE failure_reason IS NULL END",
            name="ck_benchmark_runs_failure_reason",
        ),
        CheckConstraint(
            "(scenario_content_sha256 IS NULL AND scenario_source_sha256 IS NULL) OR "
            "(status <> 'queued' AND scenario_content_sha256 IS NOT NULL AND "
            "scenario_source_sha256 IS NOT NULL AND "
            "scenario_content_sha256 COLLATE \"C\" ~ '^[0-9a-f]{64}$' AND "
            "scenario_source_sha256 COLLATE \"C\" ~ '^[0-9a-f]{64}$')",
            name="ck_benchmark_runs_scenario_fingerprints",
        ),
        Index("ix_benchmark_runs_status_created_at", "status", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    scenario_key: Mapped[str] = mapped_column(String(100))
    scenario_version: Mapped[str] = mapped_column(String(50))
    scenario_content_sha256: Mapped[str | None] = mapped_column(String(64))
    scenario_source_sha256: Mapped[str | None] = mapped_column(String(64))
    model_provider: Mapped[str] = mapped_column(String(100))
    model_name: Mapped[str] = mapped_column(String(200))
    execution_mode: Mapped[ExecutionMode] = mapped_column(
        Enum(
            ExecutionMode,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
            name="ck_benchmark_runs_execution_mode",
        ),
    )
    status: Mapped[RunStatus] = mapped_column(
        Enum(
            RunStatus,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
            name="ck_benchmark_runs_status",
        ),
        default=RunStatus.QUEUED,
        server_default=RunStatus.QUEUED.value,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure_reason: Mapped[str | None] = mapped_column(Text)


class BenchmarkSuite(Base):
    """An explicitly submitted matrix with immutable configuration."""

    __tablename__ = "benchmark_suites"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_benchmark_suites"),
        CheckConstraint("jsonb_typeof(configuration) = 'object'", name="ck_suite_configuration"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    configuration: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class BenchmarkTrial(Base):
    """The configuration and recorded outcomes of one managed run."""

    __tablename__ = "benchmark_trials"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_benchmark_trials"),
        CheckConstraint("jsonb_typeof(configuration) = 'object'", name="ck_trial_configuration"),
        CheckConstraint(
            "(suite_id IS NULL AND suite_position IS NULL) OR "
            "(suite_id IS NOT NULL AND suite_position IS NOT NULL AND "
            f"suite_position BETWEEN 1 AND {MAX_SUITE_TRIALS})",
            name="ck_trial_suite_position",
        ),
        UniqueConstraint("suite_id", "suite_position", name="uq_trial_suite_position"),
        CheckConstraint(
            "execution_id IS NULL OR termination IS NOT NULL", name="ck_trial_execution_id"
        ),
        CheckConstraint(
            "evaluation IS NULL OR (termination IS NOT DISTINCT FROM 'stop' "
            "AND jsonb_typeof(evaluation) = 'object' "
            "AND (evaluation->>'run_id') IS NOT DISTINCT FROM run_id::text)",
            name="ck_trial_evaluation",
        ),
    )

    run_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("benchmark_runs.id", name="fk_trial_run", ondelete="RESTRICT"),
        primary_key=True,
    )
    configuration: Mapped[dict] = mapped_column(JSONB)
    suite_id: Mapped[UUID | None] = mapped_column(
        Uuid, ForeignKey("benchmark_suites.id", name="fk_trial_suite", ondelete="RESTRICT")
    )
    suite_position: Mapped[int | None] = mapped_column(Integer)
    termination: Mapped[str | None] = mapped_column(String(32))
    execution_id: Mapped[UUID | None] = mapped_column(Uuid)
    evaluation: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
