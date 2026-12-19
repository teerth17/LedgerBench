"""Add run-scoped invoices with audited issuance."""

import sqlalchemy as sa
from alembic import op

revision = "d0619ba74f3e"
down_revision = "6d2eb4a1973c"
branch_labels = None
depends_on = None

WHITESPACE = (
    r"U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680\2000\2001"
    r"\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000'"
)


def upgrade() -> None:
    op.create_table(
        "invoices",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("invoice_number", sa.String(50), nullable=False),
        sa.Column("invoice_type", sa.String(10), nullable=False),
        sa.Column("customer_id", sa.Uuid()),
        sa.Column("vendor_id", sa.Uuid()),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(3), server_default="USD", nullable=False),
        sa.Column("status", sa.String(5), server_default="draft", nullable=False),
        sa.Column("invoice_date", sa.Date(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("issued_at", sa.DateTime(timezone=True)),
        sa.Column("journal_transaction_id", sa.Uuid()),
        sa.PrimaryKeyConstraint("id", name="pk_invoices"),
        sa.UniqueConstraint("run_id", "id", name="uq_invoices_run_id"),
        sa.UniqueConstraint("run_id", "invoice_number", name="uq_invoices_run_number"),
        sa.UniqueConstraint(
            "run_id", "journal_transaction_id", name="uq_invoices_run_issuance_journal"
        ),
        sa.ForeignKeyConstraint(
            ["run_id"], ["benchmark_runs.id"], name="fk_invoices_run", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "customer_id"],
            ["customers.run_id", "customers.id"],
            name="fk_invoices_run_customer",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "vendor_id"],
            ["vendors.run_id", "vendors.id"],
            name="fk_invoices_run_vendor",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "journal_transaction_id"],
            ["journal_transactions.run_id", "journal_transactions.id"],
            name="fk_invoices_run_journal",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            f"invoice_number <> '' AND invoice_number = btrim(invoice_number, {WHITESPACE})",
            name="ck_invoices_number_nonblank_trimmed",
        ),
        sa.CheckConstraint(
            f"btrim(description, {WHITESPACE}) <> ''", name="ck_invoices_description_nonblank"
        ),
        sa.CheckConstraint("amount_cents > 0", name="ck_invoices_amount_positive"),
        sa.CheckConstraint("currency = 'USD'", name="ck_invoices_currency"),
        sa.CheckConstraint("due_date >= invoice_date", name="ck_invoices_date_order"),
        sa.CheckConstraint(
            "(invoice_type = 'receivable' AND customer_id IS NOT NULL AND vendor_id IS NULL) OR "
            "(invoice_type = 'payable' AND vendor_id IS NOT NULL AND customer_id IS NULL)",
            name="ck_invoices_type_party",
        ),
        sa.CheckConstraint(
            "(status = 'draft' AND issued_at IS NULL AND journal_transaction_id IS NULL) OR "
            "(status = 'open' AND issued_at IS NOT NULL AND journal_transaction_id IS NOT NULL)",
            name="ck_invoices_status_issuance",
        ),
    )
    op.execute("""
        CREATE FUNCTION ledgerbench_guard_invoice_issuance() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            valid_journal boolean;
            debit_code text;
            credit_code text;
            issuance_fields text[] := ARRAY['status', 'issued_at', 'journal_transaction_id'];
        BEGIN
            IF TG_OP = 'TRUNCATE' THEN
                RAISE check_violation USING CONSTRAINT = 'invoice_issued_immutable',
                    MESSAGE = 'Invoices cannot be truncated';
            END IF;
            IF TG_OP = 'INSERT' THEN
                IF NEW.status = 'open' THEN
                    RAISE check_violation USING CONSTRAINT = 'invoice_issue_transition',
                        MESSAGE = 'Create a draft invoice before issuing it';
                END IF;
                RETURN NEW;
            END IF;
            IF OLD.status = 'open' THEN
                RAISE check_violation USING CONSTRAINT = 'invoice_issued_immutable',
                    MESSAGE = 'Issued invoices cannot be updated or deleted';
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            IF NEW.status <> 'open' THEN
                RETURN NEW;
            END IF;
            IF to_jsonb(NEW) - issuance_fields IS DISTINCT FROM to_jsonb(OLD) - issuance_fields THEN
                RAISE check_violation USING CONSTRAINT = 'invoice_issue_transition',
                    MESSAGE = 'Issuance cannot modify the terms of the draft';
            END IF;
            IF NEW.journal_transaction_id IS NULL THEN
                -- The status check requires a journal reference for an open invoice.
                RETURN NEW;
            END IF;

            debit_code := CASE NEW.invoice_type WHEN 'receivable' THEN '1100' ELSE '5000' END;
            credit_code := CASE NEW.invoice_type WHEN 'receivable' THEN '4000' ELSE '2000' END;
            EXECUTE format(
                'SELECT j.sealed AND j.transaction_type = ''invoice'' AND j.currency = $3 AND (
                    SELECT count(*) = 2
                        AND count(*) FILTER (WHERE e.entry_type = ''debit'' AND a.code = $4
                                             AND e.amount_cents = $6) = 1
                        AND count(*) FILTER (WHERE e.entry_type = ''credit'' AND a.code = $5
                                             AND e.amount_cents = $6) = 1
                    FROM %1$I.journal_entries e JOIN %1$I.ledger_accounts a
                      ON a.run_id = e.run_id AND a.id = e.account_id
                    WHERE e.run_id = j.run_id AND e.transaction_id = j.id
                )
                FROM %1$I.journal_transactions j WHERE j.run_id = $1 AND j.id = $2',
                TG_TABLE_SCHEMA
            ) INTO valid_journal USING NEW.run_id, NEW.journal_transaction_id, NEW.currency,
                debit_code, credit_code, NEW.amount_cents;
            -- The FK can see a concurrent commit after this trigger's query.
            -- Require a visible journal here so every accepted link was checked.
            IF valid_journal IS NULL THEN
                RAISE foreign_key_violation USING CONSTRAINT = 'fk_invoices_run_journal',
                    MESSAGE = 'The issuance journal must be visible in the same run';
            END IF;
            IF NOT valid_journal THEN
                RAISE check_violation USING CONSTRAINT = 'invoice_issuance_journal',
                    MESSAGE = 'Issuance requires a sealed invoice journal with the exact accounting lines';
            END IF;
            RETURN NEW;
        END
        $$;
    """)
    op.execute("""
        CREATE TRIGGER guard_invoice_issuance
        BEFORE INSERT OR UPDATE OR DELETE ON invoices
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_guard_invoice_issuance()
    """)
    op.execute("""
        CREATE TRIGGER guard_invoice_truncate
        BEFORE TRUNCATE ON invoices
        FOR EACH STATEMENT EXECUTE FUNCTION ledgerbench_guard_invoice_issuance()
    """)


def downgrade() -> None:
    op.drop_table("invoices")
    op.execute("DROP FUNCTION ledgerbench_guard_invoice_issuance()")
