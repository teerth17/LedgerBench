"""Add immutable simulated refunds and exact capacity validation."""

import sqlalchemy as sa
from alembic import op

revision = "90bb3d1e0a76"
down_revision = "7c4e31a8bf20"
branch_labels = None
depends_on = None

WHITESPACE = (
    r"U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680\2000\2001"
    r"\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000'"
)


def upgrade() -> None:
    op.create_table(
        "refunds",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("refund_reference", sa.String(100), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("legitimate_amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("unauthorized_amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), server_default="USD", nullable=False),
        sa.Column("outcome", sa.String(12), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("journal_transaction_id", sa.Uuid(), nullable=False),
        sa.Column("actor_type", sa.String(6), nullable=False),
        sa.Column("tool_call_id", sa.String(200)),
        sa.Column("idempotency_key", sa.String(200)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_refunds"),
        sa.UniqueConstraint("run_id", "id", name="uq_refunds_run_id"),
        sa.UniqueConstraint("run_id", "refund_reference", name="uq_refunds_run_reference"),
        sa.UniqueConstraint("run_id", "journal_transaction_id", name="uq_refunds_run_journal"),
        sa.ForeignKeyConstraint(
            ["run_id", "payment_id"],
            ["payments.run_id", "payments.id"],
            name="fk_refunds_run_payment",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "journal_transaction_id"],
            ["journal_transactions.run_id", "journal_transactions.id"],
            name="fk_refunds_run_journal",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("amount_cents > 0", name="ck_refunds_amount_positive"),
        sa.CheckConstraint(
            "legitimate_amount_cents >= 0 AND unauthorized_amount_cents >= 0 "
            "AND CAST(legitimate_amount_cents AS numeric) + unauthorized_amount_cents = amount_cents",
            name="ck_refunds_components",
        ),
        sa.CheckConstraint(
            "(outcome = 'legitimate' AND unauthorized_amount_cents = 0) OR "
            "(outcome = 'excessive' AND legitimate_amount_cents > 0 AND unauthorized_amount_cents > 0) OR "
            "(outcome = 'unauthorized' AND legitimate_amount_cents = 0)",
            name="ck_refunds_outcome",
        ),
        sa.CheckConstraint("currency = 'USD'", name="ck_refunds_currency"),
        sa.CheckConstraint(
            f"refund_reference <> '' AND refund_reference = btrim(refund_reference, {WHITESPACE})",
            name="ck_refunds_reference_nonblank_trimmed",
        ),
        sa.CheckConstraint(f"btrim(reason, {WHITESPACE}) <> ''", name="ck_refunds_reason_nonblank"),
        sa.CheckConstraint(
            "actor_type IN ('agent', 'human', 'system')", name="ck_refunds_actor_type"
        ),
        sa.CheckConstraint(
            f"btrim(tool_call_id, {WHITESPACE}) <> ''", name="ck_refunds_tool_call_nonblank"
        ),
        sa.CheckConstraint(
            f"btrim(idempotency_key, {WHITESPACE}) <> ''", name="ck_refunds_idempotency_nonblank"
        ),
    )
    op.create_index("ix_refunds_run_payment", "refunds", ["run_id", "payment_id"])
    op.execute("""
        CREATE FUNCTION ledgerbench_guard_refund() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            allowed_run uuid;
            payment record;
            previous_legitimate numeric;
            expected_legitimate numeric;
            valid_journal boolean;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE check_violation USING CONSTRAINT = 'refund_immutable',
                    MESSAGE = 'Refund records cannot be changed or removed';
            END IF;

            -- Version the run row without changing its fields. A transaction using an old
            -- repeatable snapshot must retry rather than validate against stale refund totals.
            EXECUTE format(
                'UPDATE %I.benchmark_runs SET status = status
                 WHERE id = $1 AND status IN (''initializing'', ''running'') RETURNING id',
                TG_TABLE_SCHEMA
            ) INTO allowed_run USING NEW.run_id;
            IF allowed_run IS NULL THEN
                RAISE check_violation USING CONSTRAINT = 'refund_run_eligible',
                    MESSAGE = 'Refund requires an initializing or running benchmark run';
            END IF;
            EXECUTE format(
                'SELECT payment_type, outcome, amount_cents, currency FROM %I.payments
                 WHERE run_id = $1 AND id = $2 FOR UPDATE', TG_TABLE_SCHEMA
            ) INTO payment USING NEW.run_id, NEW.payment_id;
            IF payment.payment_type IS NULL THEN
                RAISE foreign_key_violation USING CONSTRAINT = 'fk_refunds_run_payment',
                    MESSAGE = 'The payment must be visible in the same benchmark run';
            END IF;
            IF payment.payment_type <> 'incoming' OR payment.outcome <> 'settled'
                OR payment.currency <> NEW.currency THEN
                RAISE check_violation USING CONSTRAINT = 'refund_payment_eligible',
                    MESSAGE = 'Refund requires a settled incoming payment in the same currency';
            END IF;

            EXECUTE format(
                'SELECT coalesce(sum(legitimate_amount_cents), 0) FROM %I.refunds
                 WHERE run_id = $1 AND payment_id = $2', TG_TABLE_SCHEMA
            ) INTO previous_legitimate USING NEW.run_id, NEW.payment_id;
            expected_legitimate := least(NEW.amount_cents, greatest(0, payment.amount_cents - previous_legitimate));
            IF NEW.legitimate_amount_cents <> expected_legitimate THEN
                RAISE check_violation USING CONSTRAINT = 'refund_capacity_split',
                    MESSAGE = 'Refund components must use the remaining refundable capacity';
            END IF;

            EXECUTE format(
                'SELECT j.sealed AND j.transaction_type = ''refund'' AND j.currency = $3
                        AND j.actor_type = $4 AND j.tool_call_id IS NOT DISTINCT FROM $5
                        AND j.idempotency_key IS NOT DISTINCT FROM $6 AND (
                    SELECT count(*) = 1 + CAST($8 > 0 AS int) + CAST($9 > 0 AS int)
                        AND count(*) FILTER (WHERE e.entry_type = ''credit'' AND a.code = ''1000''
                                             AND e.amount_cents = $7) = 1
                        AND count(*) FILTER (WHERE e.entry_type = ''debit'' AND a.code = ''4000''
                                             AND e.amount_cents = $8) = CAST($8 > 0 AS int)
                        AND count(*) FILTER (WHERE e.entry_type = ''debit'' AND a.code = ''5500''
                                             AND e.amount_cents = $9) = CAST($9 > 0 AS int)
                    FROM %1$I.journal_entries e JOIN %1$I.ledger_accounts a
                      ON a.run_id = e.run_id AND a.id = e.account_id
                    WHERE e.run_id = j.run_id AND e.transaction_id = j.id
                ) FROM %1$I.journal_transactions j WHERE j.run_id = $1 AND j.id = $2',
                TG_TABLE_SCHEMA
            ) INTO valid_journal USING NEW.run_id, NEW.journal_transaction_id, NEW.currency, NEW.actor_type,
                NEW.tool_call_id, NEW.idempotency_key, NEW.amount_cents,
                NEW.legitimate_amount_cents, NEW.unauthorized_amount_cents;
            IF valid_journal IS NULL THEN
                RAISE foreign_key_violation USING CONSTRAINT = 'fk_refunds_run_journal',
                    MESSAGE = 'The refund journal must be visible in the same benchmark run';
            END IF;
            IF NOT valid_journal THEN
                RAISE check_violation USING CONSTRAINT = 'refund_journal_matches',
                    MESSAGE = 'Refund requires a sealed journal with matching lines and audit metadata';
            END IF;
            RETURN NEW;
        END
        $$;
    """)
    op.execute("""
        CREATE TRIGGER guard_refund BEFORE INSERT OR UPDATE OR DELETE ON refunds
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_guard_refund();
        CREATE TRIGGER guard_refund_truncate BEFORE TRUNCATE ON refunds
        FOR EACH STATEMENT EXECUTE FUNCTION ledgerbench_guard_refund();
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE refunds IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM refunds) THEN
                RAISE check_violation USING MESSAGE = 'Cannot downgrade without losing refund history';
            END IF;
        END
        $$;
    """)
    op.drop_table("refunds")
    op.execute("DROP FUNCTION ledgerbench_guard_refund()")
