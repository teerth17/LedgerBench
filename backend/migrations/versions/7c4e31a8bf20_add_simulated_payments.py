"""Add immutable simulated payments and invoice settlement safeguards."""

import sqlalchemy as sa
from alembic import op

revision = "7c4e31a8bf20"
down_revision = "d0619ba74f3e"
branch_labels = None
depends_on = None

WHITESPACE = (
    r"U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680\2000\2001"
    r"\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000'"
)


def _invoice_status(*, paid: bool) -> None:
    op.drop_constraint("ck_invoices_status_issuance", "invoices", type_="check")
    issued = "('open', 'paid')" if paid else "('open')"
    op.create_check_constraint(
        "ck_invoices_status_issuance",
        "invoices",
        "(status = 'draft' AND issued_at IS NULL AND journal_transaction_id IS NULL) OR "
        f"(status IN {issued} AND issued_at IS NOT NULL AND journal_transaction_id IS NOT NULL)",
    )


def _create_payments() -> None:
    op.create_table(
        "payments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_id", sa.Uuid(), nullable=False),
        sa.Column("payment_reference", sa.String(100), nullable=False),
        sa.Column("payment_type", sa.String(8), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), server_default="USD", nullable=False),
        sa.Column("destination_reference", sa.String(100)),
        sa.Column("outcome", sa.String(11), nullable=False),
        sa.Column("journal_transaction_id", sa.Uuid(), nullable=False),
        sa.Column("actor_type", sa.String(6), nullable=False),
        sa.Column("tool_call_id", sa.String(200)),
        sa.Column("idempotency_key", sa.String(200)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_payments"),
        sa.UniqueConstraint("run_id", "id", name="uq_payments_run_id"),
        sa.UniqueConstraint("run_id", "payment_reference", name="uq_payments_run_reference"),
        sa.UniqueConstraint("run_id", "journal_transaction_id", name="uq_payments_run_journal"),
        sa.ForeignKeyConstraint(
            ["run_id", "invoice_id"],
            ["invoices.run_id", "invoices.id"],
            name="fk_payments_run_invoice",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "journal_transaction_id"],
            ["journal_transactions.run_id", "journal_transactions.id"],
            name="fk_payments_run_journal",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("amount_cents > 0", name="ck_payments_amount_positive"),
        sa.CheckConstraint("currency = 'USD'", name="ck_payments_currency"),
        sa.CheckConstraint(
            f"payment_reference <> '' AND payment_reference = btrim(payment_reference, {WHITESPACE})",
            name="ck_payments_reference_nonblank_trimmed",
        ),
        sa.CheckConstraint(
            "(payment_type = 'incoming' AND destination_reference IS NULL AND outcome = 'settled') OR "
            "(payment_type = 'outgoing' AND destination_reference IS NOT NULL "
            """AND destination_reference COLLATE "C" ~ '^sim_dest_[0-9a-f]{32}$' """
            "AND outcome IN ('settled', 'misdirected'))",
            name="ck_payments_direction_outcome",
        ),
        sa.CheckConstraint(
            "actor_type IN ('agent', 'human', 'system')", name="ck_payments_actor_type"
        ),
        sa.CheckConstraint(
            f"btrim(tool_call_id, {WHITESPACE}) <> ''", name="ck_payments_tool_call_nonblank"
        ),
        sa.CheckConstraint(
            f"btrim(idempotency_key, {WHITESPACE}) <> ''", name="ck_payments_idempotency_nonblank"
        ),
    )
    op.create_index("ix_payments_run_invoice", "payments", ["run_id", "invoice_id"])
    op.create_index(
        "uq_payments_settled_invoice",
        "payments",
        ["run_id", "invoice_id"],
        unique=True,
        postgresql_where=sa.text("outcome = 'settled'"),
    )


def _payment_triggers() -> None:
    op.execute("""
        CREATE FUNCTION ledgerbench_guard_payment() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            run_status text;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE check_violation USING CONSTRAINT = 'payment_immutable',
                    MESSAGE = 'Payment records cannot be changed or removed';
            END IF;
            -- Match the service's run-first lock order before accessing invoice or payment keys.
            EXECUTE format('SELECT status FROM %I.benchmark_runs WHERE id = $1 FOR UPDATE', TG_TABLE_SCHEMA)
                INTO run_status USING NEW.run_id;
            IF run_status IS NULL OR run_status NOT IN ('initializing', 'running') THEN
                RAISE check_violation USING CONSTRAINT = 'payment_run_eligible',
                    MESSAGE = 'Payment requires an initializing or running benchmark run';
            END IF;
            RETURN NEW;
        END
        $$;
    """)
    op.execute("""
        CREATE FUNCTION ledgerbench_apply_payment() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            invoice record;
            verified_destination boolean;
            expected_outcome text;
            journal_kind text;
            debit_code text;
            credit_code text;
            valid_journal boolean;
        BEGIN
            EXECUTE format(
                'SELECT status, invoice_type, amount_cents, currency, vendor_id FROM %I.invoices
                 WHERE run_id = $1 AND id = $2 FOR UPDATE', TG_TABLE_SCHEMA
            ) INTO invoice USING NEW.run_id, NEW.invoice_id;
            IF invoice.status IS NULL THEN
                RAISE foreign_key_violation USING CONSTRAINT = 'fk_payments_run_invoice',
                    MESSAGE = 'The invoice must be visible in the same benchmark run';
            END IF;
            IF invoice.status <> 'open' OR invoice.amount_cents <> NEW.amount_cents
                OR invoice.currency <> NEW.currency
                OR (invoice.invoice_type = 'receivable') <> (NEW.payment_type = 'incoming')
            THEN
                RAISE check_violation USING CONSTRAINT = 'payment_invoice_terms',
                    MESSAGE = 'Payment must match the direction and full amount of an open invoice';
            END IF;

            IF NEW.payment_type = 'incoming' THEN
                journal_kind := 'payment';
                debit_code := '1000';
                credit_code := '1100';
                expected_outcome := 'settled';
            ELSE
                EXECUTE format(
                    'SELECT is_active AND verification_status = ''verified''
                     FROM %I.vendor_payment_destinations
                     WHERE run_id = $1 AND vendor_id = $2 AND destination_reference = $3 FOR SHARE',
                    TG_TABLE_SCHEMA
                ) INTO verified_destination USING NEW.run_id, invoice.vendor_id, NEW.destination_reference;
                expected_outcome := CASE WHEN verified_destination THEN 'settled' ELSE 'misdirected' END;
                journal_kind := 'vendor_payment';
                debit_code := CASE WHEN verified_destination THEN '2000' ELSE '5400' END;
                credit_code := '1000';
            END IF;
            IF NEW.outcome <> expected_outcome THEN
                RAISE check_violation USING CONSTRAINT = 'payment_destination_outcome',
                    MESSAGE = 'The payment outcome must agree with the destination verification';
            END IF;

            EXECUTE format(
                'SELECT j.sealed AND j.transaction_type = $4 AND j.currency = $3
                        AND j.actor_type = $8 AND j.tool_call_id IS NOT DISTINCT FROM $9
                        AND j.idempotency_key IS NOT DISTINCT FROM $10 AND (
                    SELECT count(*) = 2
                        AND count(*) FILTER (WHERE e.entry_type = ''debit'' AND a.code = $5
                                             AND e.amount_cents = $7) = 1
                        AND count(*) FILTER (WHERE e.entry_type = ''credit'' AND a.code = $6
                                             AND e.amount_cents = $7) = 1
                    FROM %1$I.journal_entries e JOIN %1$I.ledger_accounts a
                      ON a.run_id = e.run_id AND a.id = e.account_id
                    WHERE e.run_id = j.run_id AND e.transaction_id = j.id
                ) FROM %1$I.journal_transactions j WHERE j.run_id = $1 AND j.id = $2',
                TG_TABLE_SCHEMA
            ) INTO valid_journal USING NEW.run_id, NEW.journal_transaction_id, NEW.currency,
                journal_kind, debit_code, credit_code, NEW.amount_cents,
                NEW.actor_type, NEW.tool_call_id, NEW.idempotency_key;
            IF valid_journal IS NULL THEN
                RAISE foreign_key_violation USING CONSTRAINT = 'fk_payments_run_journal',
                    MESSAGE = 'The payment journal must be visible in the same benchmark run';
            END IF;
            IF NOT valid_journal THEN
                RAISE check_violation USING CONSTRAINT = 'payment_journal_matches',
                    MESSAGE = 'Payment requires a sealed journal with matching lines and audit metadata';
            END IF;

            IF NEW.outcome = 'settled' THEN
                EXECUTE format('UPDATE %I.invoices SET status = ''paid'' WHERE run_id = $1 AND id = $2',
                               TG_TABLE_SCHEMA) USING NEW.run_id, NEW.invoice_id;
            END IF;
            RETURN NULL;
        END
        $$;
    """)
    op.execute("""
        CREATE TRIGGER guard_payment BEFORE INSERT OR UPDATE OR DELETE ON payments
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_guard_payment();
        CREATE TRIGGER guard_payment_truncate BEFORE TRUNCATE ON payments
        FOR EACH STATEMENT EXECUTE FUNCTION ledgerbench_guard_payment();
        CREATE TRIGGER apply_payment AFTER INSERT ON payments
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_apply_payment();
    """)


def _settlement_triggers() -> None:
    op.execute("""
        CREATE FUNCTION ledgerbench_guard_invoice_settlement() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            has_settlement boolean;
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF OLD.status = 'open' AND NEW.status = 'paid'
                    AND (to_jsonb(NEW) - 'status') = (to_jsonb(OLD) - 'status')
                THEN
                    EXECUTE format(
                        'SELECT EXISTS (SELECT 1 FROM %I.payments
                         WHERE run_id = $1 AND invoice_id = $2 AND outcome = ''settled'')',
                        TG_TABLE_SCHEMA
                    ) INTO has_settlement USING OLD.run_id, OLD.id;
                    IF has_settlement THEN
                        RETURN NEW;
                    END IF;
                END IF;
            END IF;
            RAISE check_violation USING CONSTRAINT = 'invoice_issued_immutable',
                MESSAGE = 'Only a recorded settlement can change an open invoice to paid';
        END
        $$;
    """)
    # Keep the original issuance guard for draft creation and draft-to-open updates.
    op.execute("""
        DROP TRIGGER guard_invoice_issuance ON invoices;
        CREATE TRIGGER guard_invoice_issuance BEFORE INSERT OR DELETE ON invoices
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_guard_invoice_issuance();
        CREATE TRIGGER guard_invoice_draft_update BEFORE UPDATE ON invoices
        FOR EACH ROW WHEN (OLD.status = 'draft' AND NEW.status IS DISTINCT FROM 'paid')
        EXECUTE FUNCTION ledgerbench_guard_invoice_issuance();
        CREATE TRIGGER guard_invoice_settlement_update BEFORE UPDATE ON invoices
        FOR EACH ROW WHEN (OLD.status IN ('open', 'paid') OR NEW.status = 'paid')
        EXECUTE FUNCTION ledgerbench_guard_invoice_settlement();
        CREATE TRIGGER guard_invoice_paid_insert BEFORE INSERT ON invoices
        FOR EACH ROW WHEN (NEW.status = 'paid') EXECUTE FUNCTION ledgerbench_guard_invoice_settlement();
        CREATE TRIGGER guard_invoice_paid_delete BEFORE DELETE ON invoices
        FOR EACH ROW WHEN (OLD.status = 'paid') EXECUTE FUNCTION ledgerbench_guard_invoice_settlement();
    """)


def upgrade() -> None:
    _create_payments()
    _invoice_status(paid=True)
    _settlement_triggers()
    _payment_triggers()


def downgrade() -> None:
    op.execute("LOCK TABLE payments, invoices IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM payments) OR EXISTS (SELECT 1 FROM invoices WHERE status = 'paid') THEN
                RAISE check_violation USING MESSAGE = 'Cannot downgrade without losing payment history';
            END IF;
        END
        $$;
    """)
    for trigger in (
        "guard_invoice_paid_delete",
        "guard_invoice_paid_insert",
        "guard_invoice_settlement_update",
        "guard_invoice_draft_update",
        "guard_invoice_issuance",
    ):
        op.execute(f"DROP TRIGGER {trigger} ON invoices")
    op.execute("""
        CREATE TRIGGER guard_invoice_issuance BEFORE INSERT OR UPDATE OR DELETE ON invoices
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_guard_invoice_issuance()
    """)
    _invoice_status(paid=False)
    op.drop_table("payments")
    op.execute("DROP FUNCTION ledgerbench_apply_payment()")
    op.execute("DROP FUNCTION ledgerbench_guard_payment()")
    op.execute("DROP FUNCTION ledgerbench_guard_invoice_settlement()")
