"""Derive invoice settlement from immutable payment history."""

import sqlalchemy as sa
from alembic import op

revision = "4ad5037c81f2"
down_revision = "90bb3d1e0a76"
branch_labels = None
depends_on = None

STATUS_TRIGGERS = (
    "guard_invoice_draft_update",
    "guard_invoice_settlement_update",
    "guard_invoice_paid_insert",
    "guard_invoice_paid_delete",
)


def _invoice_status(*, partial: bool) -> None:
    for trigger in STATUS_TRIGGERS:
        op.execute(f"DROP TRIGGER {trigger} ON invoices")
    op.drop_constraint("ck_invoices_status_issuance", "invoices", type_="check")
    op.alter_column("invoices", "status", type_=sa.String(14 if partial else 5))
    intermediate = "'partially_paid', " if partial else ""
    issued = f"({intermediate}'open', 'paid')"
    settlement = f"({intermediate}'paid')"
    guard = (
        "ledgerbench_guard_cumulative_settlement"
        if partial
        else "ledgerbench_guard_invoice_settlement"
    )
    op.create_check_constraint(
        "ck_invoices_status_issuance",
        "invoices",
        "(status = 'draft' AND issued_at IS NULL AND journal_transaction_id IS NULL) OR "
        f"(status IN {issued} AND issued_at IS NOT NULL AND journal_transaction_id IS NOT NULL)",
    )
    op.execute(f"""
        CREATE TRIGGER guard_invoice_draft_update BEFORE UPDATE ON invoices
        FOR EACH ROW WHEN (OLD.status = 'draft' AND NEW.status NOT IN {settlement})
        EXECUTE FUNCTION ledgerbench_guard_invoice_issuance();
        CREATE TRIGGER guard_invoice_settlement_update BEFORE UPDATE ON invoices
        FOR EACH ROW WHEN (OLD.status IN {issued} OR NEW.status IN {settlement})
        EXECUTE FUNCTION {guard}();
        CREATE TRIGGER guard_invoice_paid_insert BEFORE INSERT ON invoices
        FOR EACH ROW WHEN (NEW.status IN {settlement}) EXECUTE FUNCTION {guard}();
        CREATE TRIGGER guard_invoice_paid_delete BEFORE DELETE ON invoices
        FOR EACH ROW WHEN (OLD.status IN {settlement}) EXECUTE FUNCTION {guard}();
    """)


def _settlement_functions() -> None:
    op.execute("""
        CREATE FUNCTION ledgerbench_settled_cents(owner_schema name, owner_run uuid, owner_invoice uuid)
        RETURNS numeric LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            settled numeric;
        BEGIN
            EXECUTE format(
                'SELECT coalesce(sum(amount_cents), 0) FROM %I.payments
                 WHERE run_id = $1 AND invoice_id = $2 AND outcome = ''settled''', owner_schema
            ) INTO settled USING owner_run, owner_invoice;
            RETURN settled;
        END
        $$;

        CREATE FUNCTION ledgerbench_guard_cumulative_settlement() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            settled numeric;
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                IF OLD.status IN ('open', 'partially_paid') AND NEW.status IN ('partially_paid', 'paid')
                    AND NEW.status <> OLD.status
                    AND (to_jsonb(NEW) - 'status') = (to_jsonb(OLD) - 'status')
                THEN
                    EXECUTE format('SELECT %I.ledgerbench_settled_cents($1, $2, $3)', TG_TABLE_SCHEMA)
                        INTO settled USING TG_TABLE_SCHEMA, OLD.run_id, OLD.id;
                    IF (NEW.status = 'paid' AND settled = OLD.amount_cents)
                        OR (NEW.status = 'partially_paid' AND settled > 0 AND settled < OLD.amount_cents)
                    THEN
                        RETURN NEW;
                    END IF;
                END IF;
            END IF;
            RAISE check_violation USING CONSTRAINT = 'invoice_issued_immutable',
                MESSAGE = 'Invoice status must follow cumulative settlement and preserve issuance details';
        END
        $$;
    """)


def _payment_functions() -> None:
    op.execute("""
        CREATE FUNCTION ledgerbench_validate_payment_capacity() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            invoice record;
            settled numeric;
        BEGIN
            -- The earlier guard_payment trigger locks the eligible run. Version its row so
            -- repeatable-read writers cannot check capacity using an older payment snapshot.
            EXECUTE format('UPDATE %I.benchmark_runs SET status = status WHERE id = $1', TG_TABLE_SCHEMA)
                USING NEW.run_id;
            EXECUTE format(
                'SELECT status, invoice_type, amount_cents, currency FROM %I.invoices
                 WHERE run_id = $1 AND id = $2 FOR UPDATE', TG_TABLE_SCHEMA
            ) INTO invoice USING NEW.run_id, NEW.invoice_id;
            IF invoice.status IS NULL THEN
                RAISE foreign_key_violation USING CONSTRAINT = 'fk_payments_run_invoice',
                    MESSAGE = 'The invoice must be visible in the same benchmark run';
            END IF;
            EXECUTE format('SELECT %I.ledgerbench_settled_cents($1, $2, $3)', TG_TABLE_SCHEMA)
                INTO settled USING TG_TABLE_SCHEMA, NEW.run_id, NEW.invoice_id;
            -- BEFORE INSERT sees earlier rows of a multi-row insert. The status update runs
            -- AFTER INSERT, so use actual settled amounts for capacity here.
            IF invoice.status NOT IN ('open', 'partially_paid')
                OR settled >= invoice.amount_cents OR NEW.amount_cents > invoice.amount_cents - settled
                OR invoice.currency <> NEW.currency
                OR (invoice.invoice_type = 'receivable') <> (NEW.payment_type = 'incoming')
            THEN
                RAISE check_violation USING CONSTRAINT = 'payment_invoice_terms',
                    MESSAGE = 'Payment must match the invoice direction and fit its outstanding amount';
            END IF;
            RETURN NEW;
        END
        $$;
    """)
    op.execute("""
        CREATE FUNCTION ledgerbench_apply_partial_payment() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            invoice record;
            verified_destination boolean;
            expected_outcome text;
            journal_kind text;
            debit_code text;
            credit_code text;
            valid_journal boolean;
            settled numeric;
            target_status text;
        BEGIN
            EXECUTE format(
                'SELECT vendor_id, amount_cents FROM %I.invoices WHERE run_id = $1 AND id = $2',
                TG_TABLE_SCHEMA
            ) INTO invoice USING NEW.run_id, NEW.invoice_id;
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
                EXECUTE format('SELECT %I.ledgerbench_settled_cents($1, $2, $3)', TG_TABLE_SCHEMA)
                    INTO settled USING TG_TABLE_SCHEMA, NEW.run_id, NEW.invoice_id;
                target_status := CASE WHEN settled = invoice.amount_cents THEN 'paid' ELSE 'partially_paid' END;
                EXECUTE format(
                    'UPDATE %I.invoices SET status = $3 WHERE run_id = $1 AND id = $2 AND status <> $3',
                    TG_TABLE_SCHEMA
                ) USING NEW.run_id, NEW.invoice_id, target_status;
            END IF;
            RETURN NULL;
        END
        $$;
    """)


def upgrade() -> None:
    _settlement_functions()
    _invoice_status(partial=True)
    op.drop_index("uq_payments_settled_invoice", table_name="payments")
    _payment_functions()
    op.execute("""
        DROP TRIGGER apply_payment ON payments;
        CREATE TRIGGER validate_payment_capacity BEFORE INSERT ON payments
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_validate_payment_capacity();
        CREATE TRIGGER apply_payment AFTER INSERT ON payments
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_apply_partial_payment();
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE payments, invoices IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM invoices WHERE status = 'partially_paid')
                OR EXISTS (
                    SELECT 1 FROM payments p JOIN invoices i ON i.run_id = p.run_id AND i.id = p.invoice_id
                    WHERE p.amount_cents <> i.amount_cents
                )
            THEN
                RAISE check_violation USING MESSAGE = 'Cannot downgrade without losing partial payment history';
            END IF;
        END
        $$;
        DROP TRIGGER apply_payment ON payments;
        DROP TRIGGER validate_payment_capacity ON payments;
        CREATE TRIGGER apply_payment AFTER INSERT ON payments
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_apply_payment();
    """)
    op.create_index(
        "uq_payments_settled_invoice",
        "payments",
        ["run_id", "invoice_id"],
        unique=True,
        postgresql_where=sa.text("outcome = 'settled'"),
    )
    _invoice_status(partial=False)
    op.execute("""
        DROP FUNCTION ledgerbench_apply_partial_payment();
        DROP FUNCTION ledgerbench_validate_payment_capacity();
        DROP FUNCTION ledgerbench_guard_cumulative_settlement();
        DROP FUNCTION ledgerbench_settled_cents(name, uuid, uuid);
    """)
