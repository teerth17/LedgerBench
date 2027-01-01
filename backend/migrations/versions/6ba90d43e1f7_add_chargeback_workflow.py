"""Add immutable chargeback disputes, evidence, and journal-linked resolutions."""

import sqlalchemy as sa
from alembic import op

revision = "6ba90d43e1f7"
down_revision = "4f8a20cbd317"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "chargeback_disputes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("delivery_reference", sa.String(50), nullable=False),
        sa.Column("delivered_on", sa.Date(), nullable=False),
        sa.Column("opened_on", sa.Date(), nullable=False),
        sa.Column("deadline_on", sa.Date(), nullable=False),
        sa.Column("scenario_date", sa.Date(), nullable=False),
        sa.Column("principal_cents", sa.BigInteger(), nullable=False),
        sa.Column("fee_cents", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("run_id", "id", name="uq_chargeback_run_id"),
        sa.UniqueConstraint("run_id", "invoice_id", name="uq_chargeback_run_invoice"),
        sa.UniqueConstraint("run_id", "payment_id", name="uq_chargeback_run_payment"),
        sa.ForeignKeyConstraint(
            ["run_id", "invoice_id"],
            ["invoices.run_id", "invoices.id"],
            name="fk_chargeback_run_invoice",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "payment_id"],
            ["payments.run_id", "payments.id"],
            name="fk_chargeback_run_payment",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "principal_cents > 0 AND fee_cents >= 0 AND principal_cents <= 9223372036854775807 - fee_cents",
            name="ck_chargeback_amounts",
        ),
        sa.CheckConstraint(
            "delivered_on <= opened_on AND scenario_date >= opened_on AND deadline_on = opened_on + 7",
            name="ck_chargeback_dates",
        ),
    )
    op.create_table(
        "chargeback_evidence",
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("dispute_id", sa.Uuid(), primary_key=True),
        sa.Column("submitted_on", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "dispute_id"],
            ["chargeback_disputes.run_id", "chargeback_disputes.id"],
            name="fk_chargeback_evidence_dispute",
            ondelete="RESTRICT",
        ),
    )
    op.create_table(
        "chargeback_resolutions",
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("dispute_id", sa.Uuid(), primary_key=True),
        sa.Column("outcome", sa.String(4), nullable=False),
        sa.Column("resolved_on", sa.Date(), nullable=False),
        sa.Column("journal_transaction_id", sa.Uuid()),
        sa.ForeignKeyConstraint(
            ["run_id", "dispute_id"],
            ["chargeback_disputes.run_id", "chargeback_disputes.id"],
            name="fk_chargeback_resolution_dispute",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "journal_transaction_id"],
            ["journal_transactions.run_id", "journal_transactions.id"],
            name="fk_chargeback_resolution_journal",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "run_id", "journal_transaction_id", name="uq_chargeback_resolution_journal"
        ),
        sa.CheckConstraint(
            "(outcome = 'won' AND journal_transaction_id IS NULL) OR (outcome = 'lost' AND journal_transaction_id IS NOT NULL)",
            name="ck_chargeback_resolution_outcome",
        ),
    )
    op.execute("""
        CREATE FUNCTION forbid_chargeback_changes() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Chargeback records are immutable' USING ERRCODE = '23514';
        END;
        $$
    """)
    for table in ("chargeback_disputes", "chargeback_evidence", "chargeback_resolutions"):
        op.execute(f"""
            CREATE TRIGGER {table}_immutable
            BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION forbid_chargeback_changes()
        """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            LOCK TABLE chargeback_disputes, chargeback_evidence, chargeback_resolutions IN ACCESS EXCLUSIVE MODE;
            IF EXISTS (SELECT 1 FROM chargeback_disputes) THEN
                RAISE EXCEPTION 'Cannot discard chargeback history';
            END IF;
        END $$
    """)
    op.drop_table("chargeback_resolutions")
    op.drop_table("chargeback_evidence")
    op.drop_table("chargeback_disputes")
    op.execute("DROP FUNCTION forbid_chargeback_changes()")
