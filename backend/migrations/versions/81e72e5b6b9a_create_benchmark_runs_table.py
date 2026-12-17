"""Create benchmark runs table."""

import sqlalchemy as sa
from alembic import op

revision = "81e72e5b6b9a"
down_revision = "42c071f2b715"
branch_labels = None
depends_on = None

_WHITESPACE = (
    r"U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680\2000\2001"
    r"\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000'"
)


def upgrade() -> None:
    op.create_table(
        "benchmark_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("scenario_key", sa.String(100), nullable=False),
        sa.Column("scenario_version", sa.String(50), nullable=False),
        sa.Column("model_provider", sa.String(100), nullable=False),
        sa.Column("model_name", sa.String(200), nullable=False),
        sa.Column("execution_mode", sa.String(11), nullable=False),
        sa.Column("status", sa.String(12), server_default="queued", nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("failure_reason", sa.Text()),
        sa.PrimaryKeyConstraint("id", name="pk_benchmark_runs"),
        sa.CheckConstraint(
            f"btrim(scenario_key, {_WHITESPACE}) <> ''",
            name="ck_benchmark_runs_scenario_key_nonblank",
        ),
        sa.CheckConstraint(
            f"btrim(scenario_version, {_WHITESPACE}) <> ''",
            name="ck_benchmark_runs_scenario_version_nonblank",
        ),
        sa.CheckConstraint(
            f"btrim(model_provider, {_WHITESPACE}) <> ''",
            name="ck_benchmark_runs_model_provider_nonblank",
        ),
        sa.CheckConstraint(
            f"btrim(model_name, {_WHITESPACE}) <> ''",
            name="ck_benchmark_runs_model_name_nonblank",
        ),
        sa.CheckConstraint(
            "execution_mode IN ('protected', 'unprotected')",
            name="ck_benchmark_runs_execution_mode",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'initializing', 'running', 'evaluating', "
            "'completed', 'failed', 'cancelled', 'timed_out')",
            name="ck_benchmark_runs_status",
        ),
        sa.CheckConstraint(
            "(status = 'queued' AND started_at IS NULL) OR status = 'cancelled' OR (status "
            "NOT IN ('queued', 'cancelled') AND started_at IS NOT NULL)",
            name="ck_benchmark_runs_started_at_by_status",
        ),
        sa.CheckConstraint(
            "(status IN ('completed', 'failed', 'cancelled', 'timed_out')) = (completed_at IS "
            "NOT NULL)",
            name="ck_benchmark_runs_completed_at_by_status",
        ),
        sa.CheckConstraint(
            "(started_at IS NULL OR started_at >= created_at) AND (completed_at IS NULL OR "
            "completed_at >= created_at) AND (started_at IS NULL OR completed_at IS NULL OR "
            "completed_at >= started_at)",
            name="ck_benchmark_runs_timestamp_order",
        ),
        sa.CheckConstraint(
            "CASE WHEN status = 'failed' THEN failure_reason IS NOT NULL AND failure_reason "
            "IN ('initialization_failed', 'execution_failed', 'evaluation_failed') WHEN "
            "status = 'timed_out' THEN failure_reason IS NOT NULL AND failure_reason = "
            "'deadline_exceeded' ELSE failure_reason IS NULL END",
            name="ck_benchmark_runs_failure_reason",
        ),
    )
    op.create_index(
        "ix_benchmark_runs_status_created_at",
        "benchmark_runs",
        ["status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_benchmark_runs_status_created_at", table_name="benchmark_runs")
    op.drop_table("benchmark_runs")
