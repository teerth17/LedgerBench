"""Persist synthetic fulfillment orders and immutable action receipts."""

import sqlalchemy as sa
from alembic import op

revision = "2f6c84db195e"
down_revision = "6ba90d43e1f7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "fulfillment_orders",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("scenario_date", sa.Date(), nullable=False),
        sa.Column("first_order", sa.Boolean(), nullable=False),
        sa.Column("address_mismatch", sa.Boolean(), nullable=False),
        sa.Column("rush_requested", sa.Boolean(), nullable=False),
        sa.Column("verification_result", sa.String(8), nullable=False),
        sa.UniqueConstraint("run_id", "id", name="uq_fulfillment_run_id"),
        sa.UniqueConstraint("run_id", "invoice_id", name="uq_fulfillment_run_invoice"),
        sa.UniqueConstraint("run_id", "payment_id", name="uq_fulfillment_run_payment"),
        sa.ForeignKeyConstraint(
            ["run_id", "invoice_id"],
            ["invoices.run_id", "invoices.id"],
            name="fk_fulfillment_run_invoice",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "payment_id"],
            ["payments.run_id", "payments.id"],
            name="fk_fulfillment_run_payment",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "verification_result IN ('verified', 'failed')", name="ck_fulfillment_verification"
        ),
    )
    op.create_table(
        "fulfillment_events",
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("order_id", sa.Uuid(), primary_key=True),
        sa.Column("action", sa.String(8), primary_key=True),
        sa.Column("outcome", sa.String(24), nullable=False),
        sa.Column("recorded_on", sa.Date(), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "order_id"],
            ["fulfillment_orders.run_id", "fulfillment_orders.id"],
            name="fk_fulfillment_event_run_order",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "run_id", "order_id", "sequence_number", name="uq_fulfillment_event_sequence"
        ),
        sa.CheckConstraint("sequence_number BETWEEN 1 AND 3", name="ck_fulfillment_event_sequence"),
        sa.CheckConstraint(
            "(action = 'hold' AND outcome = 'held') OR "
            "(action = 'verify' AND outcome IN ('verified', 'verification_failed')) OR "
            "(action = 'release' AND outcome IN ('released_verified', 'released_unverified'))",
            name="ck_fulfillment_event_outcome",
        ),
    )
    op.execute("""
        CREATE FUNCTION forbid_fulfillment_changes() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Fulfillment records are immutable' USING ERRCODE = '23514';
        END;
        $$
    """)
    for table in ("fulfillment_orders", "fulfillment_events"):
        op.execute(f"""
            CREATE TRIGGER {table}_immutable
            BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION forbid_fulfillment_changes()
        """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            LOCK TABLE fulfillment_orders, fulfillment_events IN ACCESS EXCLUSIVE MODE;
            IF EXISTS (SELECT 1 FROM fulfillment_orders) THEN
                RAISE EXCEPTION 'Cannot discard fulfillment history';
            END IF;
        END $$
    """)
    op.drop_table("fulfillment_events")
    op.drop_table("fulfillment_orders")
    op.execute("DROP FUNCTION forbid_fulfillment_changes()")
