"""Persist trial configuration and outcomes alongside the run lifecycle."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "c9e37a1c6b42"
down_revision = "b2f41c8a9de3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "benchmark_trials",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("configuration", JSONB(), nullable=False),
        sa.Column("termination", sa.String(32)),
        sa.Column("execution_id", sa.Uuid()),
        sa.Column("evaluation", JSONB()),
        sa.PrimaryKeyConstraint("run_id", name="pk_benchmark_trials"),
        sa.ForeignKeyConstraint(
            ["run_id"], ["benchmark_runs.id"], name="fk_trial_run", ondelete="RESTRICT"
        ),
        sa.CheckConstraint("jsonb_typeof(configuration) = 'object'", name="ck_trial_configuration"),
        sa.CheckConstraint(
            "execution_id IS NULL OR termination IS NOT NULL", name="ck_trial_execution_id"
        ),
        sa.CheckConstraint(
            "evaluation IS NULL OR (termination IS NOT DISTINCT FROM 'stop' "
            "AND jsonb_typeof(evaluation) = 'object' "
            "AND (evaluation->>'run_id') IS NOT DISTINCT FROM run_id::text)",
            name="ck_trial_evaluation",
        ),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM benchmark_trials)")):
        raise RuntimeError("Cannot downgrade while benchmark trial history exists.")
    op.drop_table("benchmark_trials")
