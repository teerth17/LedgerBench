"""Persist suite submissions and ordered trial membership."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "e6d17a02bc45"
down_revision = "c9e37a1c6b42"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "benchmark_suites",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("configuration", JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_benchmark_suites"),
        sa.CheckConstraint("jsonb_typeof(configuration) = 'object'", name="ck_suite_configuration"),
    )
    op.add_column("benchmark_trials", sa.Column("suite_id", sa.Uuid()))
    op.add_column("benchmark_trials", sa.Column("suite_position", sa.Integer()))
    op.create_foreign_key(
        "fk_trial_suite",
        "benchmark_trials",
        "benchmark_suites",
        ["suite_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_trial_suite_position", "benchmark_trials", ["suite_id", "suite_position"]
    )
    op.create_check_constraint(
        "ck_trial_suite_position",
        "benchmark_trials",
        "(suite_id IS NULL AND suite_position IS NULL) OR "
        "(suite_id IS NOT NULL AND suite_position IS NOT NULL AND suite_position BETWEEN 1 AND 32)",
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM benchmark_suites)")):
        raise RuntimeError("Cannot downgrade while benchmark suite history exists.")
    op.drop_constraint("ck_trial_suite_position", "benchmark_trials", type_="check")
    op.drop_constraint("uq_trial_suite_position", "benchmark_trials", type_="unique")
    op.drop_constraint("fk_trial_suite", "benchmark_trials", type_="foreignkey")
    op.drop_column("benchmark_trials", "suite_position")
    op.drop_column("benchmark_trials", "suite_id")
    op.drop_table("benchmark_suites")
