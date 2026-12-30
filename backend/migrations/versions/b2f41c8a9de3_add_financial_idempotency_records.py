"""Store immutable receipts for explicit financial idempotency keys."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "b2f41c8a9de3"
down_revision = "aa54e8a7c110"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "financial_idempotency_records",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("key_digest", sa.String(64), nullable=False),
        sa.Column("request_fingerprint", sa.String(64), nullable=False),
        sa.Column("output", JSONB(), nullable=False),
        sa.Column("payment_reference", sa.String(100)),
        sa.Column("refund_reference", sa.String(100)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("run_id", "operation", "key_digest"),
        sa.ForeignKeyConstraint(
            ["run_id"], ["benchmark_runs.id"], ondelete="RESTRICT", name="fk_idempotency_run"
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "payment_reference"],
            ["payments.run_id", "payments.payment_reference"],
            ondelete="RESTRICT",
            name="fk_idempotency_run_payment",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "refund_reference"],
            ["refunds.run_id", "refunds.refund_reference"],
            ondelete="RESTRICT",
            name="fk_idempotency_run_refund",
        ),
        sa.UniqueConstraint("run_id", "payment_reference", name="uq_idempotency_run_payment"),
        sa.UniqueConstraint("run_id", "refund_reference", name="uq_idempotency_run_refund"),
        sa.CheckConstraint(
            "key_digest ~ '^[0-9a-f]{64}$' AND request_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_idempotency_digests",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(output) = 'object' AND octet_length(output::text) <= 4096",
            name="ck_idempotency_output",
        ),
        sa.CheckConstraint(
            "(operation = 'execute_vendor_payment' AND payment_reference IS NOT NULL "
            "AND refund_reference IS NULL AND payment_reference ~ '^tool_[0-9a-f]{32}$' "
            "AND (output->>'payment_ref') IS NOT DISTINCT FROM payment_reference) OR "
            "(operation = 'issue_refund' AND refund_reference IS NOT NULL "
            "AND payment_reference IS NULL AND refund_reference ~ '^tool_[0-9a-f]{32}$' "
            "AND (output->>'refund_ref') IS NOT DISTINCT FROM refund_reference)",
            name="ck_idempotency_effect",
        ),
    )
    op.execute("""
        CREATE FUNCTION forbid_financial_idempotency_changes() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Financial idempotency receipts are immutable' USING ERRCODE = '23514';
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER financial_idempotency_immutable
        BEFORE UPDATE OR DELETE OR TRUNCATE ON financial_idempotency_records
        FOR EACH STATEMENT EXECUTE FUNCTION forbid_financial_idempotency_changes()
    """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            LOCK TABLE financial_idempotency_records IN ACCESS EXCLUSIVE MODE;
            IF EXISTS (SELECT 1 FROM financial_idempotency_records) THEN
                RAISE EXCEPTION 'Cannot discard successful financial idempotency receipts';
            END IF;
        END $$
    """)
    op.drop_table("financial_idempotency_records")
    op.execute("DROP FUNCTION forbid_financial_idempotency_changes()")
