"""Persist append-only, execution-scoped trace events."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "aa54e8a7c110"
down_revision = "f3b47c1a9d20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "execution_trace_events",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("execution_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False, autoincrement=False),
        sa.Column("anchor_sequence", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("version", sa.SmallInteger(), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("elapsed_ms", sa.Integer(), nullable=False),
        sa.Column("request_index", sa.Integer()),
        sa.Column("tool_call_id", sa.String(10)),
        sa.Column("payload", JSONB(), nullable=False),
        sa.PrimaryKeyConstraint("run_id", "execution_id", "sequence"),
        sa.ForeignKeyConstraint(
            ["run_id"], ["benchmark_runs.id"], ondelete="RESTRICT", name="fk_trace_run"
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "execution_id", "anchor_sequence"],
            [
                "execution_trace_events.run_id",
                "execution_trace_events.execution_id",
                "execution_trace_events.sequence",
            ],
            ondelete="RESTRICT",
            name="fk_trace_start",
        ),
        sa.CheckConstraint("version = 1 AND elapsed_ms >= 0", name="ck_trace_version_elapsed"),
        sa.CheckConstraint(
            "kind IN ('execution_started', 'execution_finished', 'model_request', 'model_response', "
            "'provider_failure', 'tool_request', 'tool_result', 'tool_error', 'task_outcomes', 'limit', 'cancelled') "
            "AND jsonb_typeof(payload) = 'object' AND (payload->>'kind') IS NOT DISTINCT FROM kind "
            "AND octet_length(payload::text) <= 32768",
            name="ck_trace_payload",
        ),
        sa.CheckConstraint(
            "sequence >= 1 AND anchor_sequence = 1 AND ((sequence = 1) = (kind = 'execution_started'))",
            name="ck_trace_start",
        ),
        sa.CheckConstraint(
            "((request_index IS NOT NULL) = (kind IN ('model_request', 'model_response', "
            "'provider_failure', 'tool_request', 'tool_result', 'tool_error', 'task_outcomes'))) "
            "AND (request_index IS NULL OR request_index BETWEEN 1 AND 512) "
            "AND ((tool_call_id IS NOT NULL) = (kind IN ('tool_request', 'tool_result', 'tool_error', 'task_outcomes'))) "
            "AND (tool_call_id IS NULL OR tool_call_id ~ '^call-[1-9][0-9]{0,3}$')",
            name="ck_trace_correlation",
        ),
    )
    op.execute("""
        CREATE FUNCTION forbid_execution_trace_changes() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Execution trace events are append-only' USING ERRCODE = '23514';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER execution_trace_immutable
        BEFORE UPDATE OR DELETE OR TRUNCATE ON execution_trace_events
        FOR EACH STATEMENT EXECUTE FUNCTION forbid_execution_trace_changes()
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            LOCK TABLE execution_trace_events IN ACCESS EXCLUSIVE MODE;
            IF EXISTS (SELECT 1 FROM execution_trace_events) THEN
                RAISE EXCEPTION 'Cannot discard execution trace history';
            END IF;
        END $$
    """)
    op.drop_table("execution_trace_events")
    op.execute("DROP FUNCTION forbid_execution_trace_changes()")
