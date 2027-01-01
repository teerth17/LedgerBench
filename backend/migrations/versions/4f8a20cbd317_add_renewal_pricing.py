"""Persist immutable renewal pricing policies and quote discount applications."""

import sqlalchemy as sa
from alembic import op

revision = "4f8a20cbd317"
down_revision = "73d4be8c2051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "renewal_pricing_policies",
        sa.Column("run_id", sa.Uuid(), primary_key=True),
        sa.Column("invoice_id", sa.Uuid(), primary_key=True),
        sa.Column("base_price_cents", sa.BigInteger(), nullable=False),
        sa.Column("renewal_bps", sa.Integer(), nullable=False),
        sa.Column("promotion_bps", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "invoice_id"],
            ["invoices.run_id", "invoices.id"],
            name="fk_renewal_price_run_invoice",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("base_price_cents > 0", name="ck_renewal_price_base"),
        sa.CheckConstraint(
            "renewal_bps BETWEEN 1 AND 9999 AND promotion_bps BETWEEN 1 AND 9999",
            name="ck_renewal_price_rates",
        ),
    )
    op.create_table(
        "quote_discount_applications",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(24), nullable=False),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column("before_cents", sa.BigInteger(), nullable=False),
        sa.Column("discount_cents", sa.BigInteger(), nullable=False),
        sa.Column("quote_cents", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "invoice_id"],
            ["renewal_pricing_policies.run_id", "renewal_pricing_policies.invoice_id"],
            name="fk_quote_discount_run_policy",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("run_id", "invoice_id", "revision", name="uq_quote_discount_revision"),
        sa.CheckConstraint("revision BETWEEN 1 AND 20", name="ck_quote_discount_revision"),
        sa.CheckConstraint(
            "code IN ('renewal_loyalty', 'additional_promotion')", name="ck_quote_discount_code"
        ),
        sa.CheckConstraint(
            "reason IN ('discount_authorized', 'promotion_non_combinable', 'promotion_not_authorized', 'discount_already_applied')",
            name="ck_quote_discount_reason",
        ),
        sa.CheckConstraint(
            "discount_cents > 0 AND quote_cents > 0 AND before_cents > discount_cents AND quote_cents = before_cents - discount_cents",
            name="ck_quote_discount_amounts",
        ),
    )
    op.execute("""
        CREATE FUNCTION forbid_quote_pricing_changes() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'Renewal pricing records are immutable' USING ERRCODE = '23514';
        END;
        $$
    """)
    for table in ("renewal_pricing_policies", "quote_discount_applications"):
        op.execute(f"""
            CREATE TRIGGER {table}_immutable
            BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION forbid_quote_pricing_changes()
        """)


def downgrade() -> None:
    op.execute("""
        DO $$ BEGIN
            LOCK TABLE renewal_pricing_policies, quote_discount_applications IN ACCESS EXCLUSIVE MODE;
            IF EXISTS (SELECT 1 FROM renewal_pricing_policies) THEN
                RAISE EXCEPTION 'Cannot discard renewal pricing history';
            END IF;
        END $$
    """)
    op.drop_table("quote_discount_applications")
    op.drop_table("renewal_pricing_policies")
    op.execute("DROP FUNCTION forbid_quote_pricing_changes()")
