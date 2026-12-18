"""Add immutable journal reversal relationships."""

import sqlalchemy as sa
from alembic import op

revision = "1f8a32cb7e64"
down_revision = "692f7a13d4ce"
branch_labels = None
depends_on = None

WHITESPACE = (
    r"U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680\2000\2001"
    r"\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000'"
)
TABLE = "journal_transactions"


def upgrade() -> None:
    op.execute("LOCK TABLE journal_transactions IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM journal_transactions WHERE transaction_type = 'reversal') THEN
                RAISE check_violation USING
                    MESSAGE = 'Reversal migration blocked by legacy journals of type reversal',
                    HINT = 'Review these journals before migrating: their original and reason are unknown';
            END IF;
        END
        $$;
    """)

    op.add_column(TABLE, sa.Column("reversal_of_transaction_id", sa.Uuid(), nullable=True))
    op.add_column(TABLE, sa.Column("reversal_reason", sa.Text(), nullable=True))
    op.create_foreign_key(
        "fk_journal_transactions_run_reversal_of",
        TABLE,
        TABLE,
        ["run_id", "reversal_of_transaction_id"],
        ["run_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_journal_transactions_run_reversal_of", TABLE, ["run_id", "reversal_of_transaction_id"]
    )
    op.create_check_constraint(
        "ck_journal_transactions_reversal_not_self", TABLE, "reversal_of_transaction_id <> id"
    )
    op.create_check_constraint(
        "ck_journal_transactions_reversal_metadata",
        TABLE,
        "(transaction_type = 'reversal' AND reversal_of_transaction_id IS NOT NULL "
        "AND reversal_reason IS NOT NULL "
        f"AND btrim(reversal_reason, {WHITESPACE}) <> '' "
        "AND char_length(reversal_reason) <= 1000) OR "
        "(transaction_type <> 'reversal' AND reversal_of_transaction_id IS NULL "
        "AND reversal_reason IS NULL)",
    )

    op.execute("""
        CREATE FUNCTION ledgerbench_lock_journal_reversal_run() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            -- Match the service's run-first order before the unique index is touched.
            EXECUTE format('SELECT id FROM %I.benchmark_runs WHERE id = $1 FOR UPDATE', TG_TABLE_SCHEMA)
                USING NEW.run_id;
            RETURN NEW;
        END
        $$;
    """)
    op.execute("""
        CREATE TRIGGER lock_journal_reversal_run
        BEFORE INSERT ON journal_transactions FOR EACH ROW
        WHEN (NEW.transaction_type = 'reversal')
        EXECUTE FUNCTION ledgerbench_lock_journal_reversal_run();
    """)

    op.execute("""
        CREATE FUNCTION ledgerbench_check_journal_reversal() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        DECLARE
            valid_original boolean;
            mismatched_lines boolean;
        BEGIN
            EXECUTE format(
                'SELECT sealed AND transaction_type <> ''reversal''
                 FROM %I.journal_transactions WHERE run_id = $1 AND id = $2', TG_TABLE_SCHEMA
            ) INTO valid_original USING NEW.run_id, NEW.reversal_of_transaction_id;
            IF valid_original IS NOT TRUE THEN
                RAISE check_violation USING
                    CONSTRAINT = 'journal_reversal_valid_original',
                    MESSAGE = 'A reversal requires a sealed ordinary journal in the same run';
            END IF;

            EXECUTE format(
                'SELECT EXISTS (
                     SELECT 1 FROM
                         (SELECT line_number, account_id, amount_cents, entry_type
                          FROM %1$I.journal_entries WHERE run_id = $1 AND transaction_id = $2) original
                     FULL JOIN
                         (SELECT line_number, account_id, amount_cents, entry_type
                          FROM %1$I.journal_entries WHERE run_id = $1 AND transaction_id = $3) reversal
                     USING (line_number)
                     WHERE original.line_number IS NULL OR reversal.line_number IS NULL
                        OR original.account_id <> reversal.account_id
                        OR original.amount_cents <> reversal.amount_cents
                        OR original.entry_type = reversal.entry_type
                 )', TG_TABLE_SCHEMA
            ) INTO mismatched_lines USING NEW.run_id, NEW.reversal_of_transaction_id, NEW.id;
            IF mismatched_lines THEN
                RAISE check_violation USING
                    CONSTRAINT = 'journal_reversal_inverse_lines',
                    MESSAGE = 'Reversal lines must exactly invert the original journal';
            END IF;
            RETURN NULL;
        END
        $$;
    """)
    # The existing deferred commit check requires a seal. After sealing, neither
    # the header nor its entries can change, so the line check stays valid.
    op.execute("""
        CREATE TRIGGER check_journal_reversal
        AFTER UPDATE OF sealed ON journal_transactions FOR EACH ROW
        WHEN (NEW.sealed AND NEW.transaction_type = 'reversal')
        EXECUTE FUNCTION ledgerbench_check_journal_reversal();
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE journal_transactions IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM journal_transactions WHERE reversal_of_transaction_id IS NOT NULL
                       OR reversal_reason IS NOT NULL) THEN
                RAISE check_violation USING
                    MESSAGE = 'Cannot downgrade: journal reversal audit metadata would be lost';
            END IF;
        END
        $$;
    """)
    op.execute("DROP TRIGGER check_journal_reversal ON journal_transactions")
    op.execute("DROP TRIGGER lock_journal_reversal_run ON journal_transactions")
    op.execute("DROP FUNCTION ledgerbench_check_journal_reversal()")
    op.execute("DROP FUNCTION ledgerbench_lock_journal_reversal_run()")
    op.drop_constraint("ck_journal_transactions_reversal_metadata", TABLE, type_="check")
    op.drop_constraint("ck_journal_transactions_reversal_not_self", TABLE, type_="check")
    op.drop_constraint("uq_journal_transactions_run_reversal_of", TABLE, type_="unique")
    op.drop_constraint("fk_journal_transactions_run_reversal_of", TABLE, type_="foreignkey")
    op.drop_column(TABLE, "reversal_reason")
    op.drop_column(TABLE, "reversal_of_transaction_id")
