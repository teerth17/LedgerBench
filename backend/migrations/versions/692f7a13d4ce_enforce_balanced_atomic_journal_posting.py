"""Enforce balanced and atomic journal posting."""

import sqlalchemy as sa
from alembic import op

revision = "692f7a13d4ce"
down_revision = "5fa1a4c9e8bd"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("LOCK TABLE journal_transactions, journal_entries IN ACCESS EXCLUSIVE MODE")

    op.execute("""
        CREATE FUNCTION ledgerbench_assert_journal_balance(
            journal_schema name, owner_id uuid, journal_id uuid
        ) RETURNS void
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            debit_count bigint;
            credit_count bigint;
            debits numeric;
            credits numeric;
        BEGIN
            EXECUTE format(
                'SELECT count(*) FILTER (WHERE entry_type = ''debit''),
                        count(*) FILTER (WHERE entry_type = ''credit''),
                        coalesce(sum(amount_cents) FILTER (WHERE entry_type = ''debit''), 0),
                        coalesce(sum(amount_cents) FILTER (WHERE entry_type = ''credit''), 0)
                 FROM %I.journal_entries WHERE run_id = $1 AND transaction_id = $2',
                journal_schema
            ) INTO debit_count, credit_count, debits, credits USING owner_id, journal_id;

            IF debit_count = 0 OR credit_count = 0 OR debits <> credits THEN
                RAISE check_violation USING
                    CONSTRAINT = 'journal_transaction_balanced',
                    MESSAGE = 'Journal requires equal positive debit and credit totals';
            END IF;
        END
        $$;
    """)

    op.execute("""
        DO $$
        DECLARE
            journal record;
        BEGIN
            FOR journal IN SELECT run_id, id FROM journal_transactions LOOP
                PERFORM ledgerbench_assert_journal_balance(current_schema(), journal.run_id, journal.id);
            END LOOP;
        EXCEPTION WHEN check_violation THEN
            RAISE check_violation USING
                MESSAGE = 'Journal posting migration blocked by an incomplete or unbalanced existing journal',
                DETAIL = format('Benchmark run %s, transaction %s', journal.run_id, journal.id);
        END
        $$;
    """)
    op.add_column(
        "journal_transactions",
        sa.Column("sealed", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.execute("UPDATE journal_transactions SET sealed = true")

    op.execute("""
        CREATE FUNCTION ledgerbench_guard_journal_header() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.sealed IS NOT FALSE THEN
                    RAISE check_violation USING
                        CONSTRAINT = 'journal_header_seal_transition',
                        MESSAGE = 'Create the journal header before sealing it';
                END IF;
                RETURN NEW;
            END IF;
            IF TG_OP <> 'UPDATE' THEN
                RAISE check_violation USING
                    CONSTRAINT = 'journal_header_immutable',
                    MESSAGE = 'Journal headers cannot be deleted';
            END IF;
            IF OLD.sealed OR NEW.sealed IS NOT TRUE
                OR (to_jsonb(NEW) - 'sealed') IS DISTINCT FROM (to_jsonb(OLD) - 'sealed')
            THEN
                RAISE check_violation USING
                    CONSTRAINT = 'journal_header_immutable',
                    MESSAGE = 'The only journal header update allowed is its first seal';
            END IF;
            EXECUTE format('SELECT %I.ledgerbench_assert_journal_balance($1, $2, $3)', TG_TABLE_SCHEMA)
                USING TG_TABLE_SCHEMA, NEW.run_id, NEW.id;
            RETURN NEW;
        END
        $$;
    """)
    op.execute("""
        CREATE FUNCTION ledgerbench_guard_journal_entry() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            header_sealed boolean;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE check_violation USING
                    CONSTRAINT = 'journal_entry_immutable',
                    MESSAGE = 'Journal entries cannot be updated or deleted';
            END IF;

            EXECUTE format(
                'SELECT sealed FROM %I.journal_transactions WHERE run_id = $1 AND id = $2 FOR UPDATE',
                TG_TABLE_SCHEMA
            ) INTO header_sealed USING NEW.run_id, NEW.transaction_id;

            IF header_sealed IS NULL THEN
                RAISE foreign_key_violation USING
                    CONSTRAINT = 'fk_journal_entries_run_transaction',
                    MESSAGE = 'The journal header must exist in the same run and be visible';
            END IF;
            IF header_sealed THEN
                RAISE check_violation USING
                    CONSTRAINT = 'journal_entry_sealed_header',
                    MESSAGE = 'Cannot add journal entries after sealing';
            END IF;
            RETURN NEW;
        END
        $$;
    """)
    op.execute("""
        CREATE FUNCTION ledgerbench_check_journal_commit() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            header_sealed boolean;
        BEGIN
            EXECUTE format('SELECT %I.ledgerbench_assert_journal_balance($1, $2, $3)', TG_TABLE_SCHEMA)
                USING TG_TABLE_SCHEMA, NEW.run_id, NEW.id;
            EXECUTE format(
                'SELECT sealed FROM %I.journal_transactions WHERE run_id = $1 AND id = $2',
                TG_TABLE_SCHEMA
            ) INTO header_sealed USING NEW.run_id, NEW.id;
            IF header_sealed IS NOT TRUE THEN
                RAISE check_violation USING
                    CONSTRAINT = 'journal_transaction_sealed',
                    MESSAGE = 'A journal must be sealed before commit';
            END IF;
            RETURN NULL;
        END
        $$;
    """)

    op.execute("""
        CREATE TRIGGER guard_journal_header
        BEFORE INSERT OR UPDATE OR DELETE ON journal_transactions
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_guard_journal_header()
    """)
    op.execute("""
        CREATE TRIGGER guard_journal_header_truncate
        BEFORE TRUNCATE ON journal_transactions
        FOR EACH STATEMENT EXECUTE FUNCTION ledgerbench_guard_journal_header()
    """)
    op.execute("""
        CREATE TRIGGER guard_journal_entry
        BEFORE INSERT OR UPDATE OR DELETE ON journal_entries
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_guard_journal_entry()
    """)
    op.execute("""
        CREATE TRIGGER guard_journal_entry_truncate
        BEFORE TRUNCATE ON journal_entries
        FOR EACH STATEMENT EXECUTE FUNCTION ledgerbench_guard_journal_entry()
    """)
    # Every new header queues a check. Line writes can only add to an open, locked
    # header. Sealing is one-way, so no entry can invalidate a checked journal.
    op.execute("""
        CREATE CONSTRAINT TRIGGER check_journal_commit
        AFTER INSERT ON journal_transactions DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION ledgerbench_check_journal_commit()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER check_journal_commit ON journal_transactions")
    op.execute("DROP TRIGGER guard_journal_entry_truncate ON journal_entries")
    op.execute("DROP TRIGGER guard_journal_entry ON journal_entries")
    op.execute("DROP TRIGGER guard_journal_header_truncate ON journal_transactions")
    op.execute("DROP TRIGGER guard_journal_header ON journal_transactions")
    op.execute("DROP FUNCTION ledgerbench_check_journal_commit()")
    op.execute("DROP FUNCTION ledgerbench_guard_journal_entry()")
    op.execute("DROP FUNCTION ledgerbench_guard_journal_header()")
    op.execute("DROP FUNCTION ledgerbench_assert_journal_balance(name, uuid, uuid)")
    op.drop_column("journal_transactions", "sealed")
