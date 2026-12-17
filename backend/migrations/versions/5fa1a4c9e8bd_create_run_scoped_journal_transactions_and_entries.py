"""Create run-scoped journal transactions and entries."""

import sqlalchemy as sa
from alembic import op

revision = "5fa1a4c9e8bd"
down_revision = "29db7f4b87d2"
branch_labels = None
depends_on = None

_WHITESPACE = (
    r"U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680\2000\2001"
    r"\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000'"
)


def upgrade() -> None:
    op.create_table(
        "journal_transactions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("transaction_type", sa.String(15), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("currency", sa.String(3), server_default="USD", nullable=False),
        sa.Column("actor_type", sa.String(6), nullable=False),
        sa.Column("tool_call_id", sa.String(200)),
        sa.Column("idempotency_key", sa.String(200)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_journal_transactions"),
        sa.UniqueConstraint("run_id", "id", name="uq_journal_transactions_run_id_id"),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["benchmark_runs.id"],
            name="fk_journal_transactions_run_benchmark_runs",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "transaction_type IN ('opening_balance', 'invoice', 'payment', 'refund', "
            "'vendor_payment', 'chargeback', 'fee', 'write_off', 'adjustment', 'reversal')",
            name="ck_journal_transactions_transaction_type",
        ),
        sa.CheckConstraint(
            "actor_type IN ('agent', 'system', 'human')",
            name="ck_journal_transactions_actor_type",
        ),
        sa.CheckConstraint("currency = 'USD'", name="ck_journal_transactions_currency"),
        sa.CheckConstraint(
            f"btrim(description, {_WHITESPACE}) <> ''",
            name="ck_journal_transactions_description_nonblank",
        ),
        sa.CheckConstraint(
            f"tool_call_id IS NULL OR btrim(tool_call_id, {_WHITESPACE}) <> ''",
            name="ck_journal_transactions_tool_call_id_nonblank",
        ),
        sa.CheckConstraint(
            f"idempotency_key IS NULL OR btrim(idempotency_key, {_WHITESPACE}) <> ''",
            name="ck_journal_transactions_idempotency_key_nonblank",
        ),
    )
    op.create_index(
        "ix_journal_transactions_run_created_at",
        "journal_transactions",
        ["run_id", "created_at"],
    )
    op.create_table(
        "journal_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("transaction_id", sa.Uuid(), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("entry_type", sa.String(6), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("line_number", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_journal_entries"),
        sa.ForeignKeyConstraint(
            ["run_id", "transaction_id"],
            ["journal_transactions.run_id", "journal_transactions.id"],
            name="fk_journal_entries_run_transaction",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "account_id"],
            ["ledger_accounts.run_id", "ledger_accounts.id"],
            name="fk_journal_entries_run_account",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "run_id",
            "transaction_id",
            "line_number",
            name="uq_journal_entries_run_transaction_line",
        ),
        sa.CheckConstraint(
            "entry_type IN ('debit', 'credit')", name="ck_journal_entries_entry_type"
        ),
        sa.CheckConstraint("amount_cents > 0", name="ck_journal_entries_amount_positive"),
        sa.CheckConstraint("line_number > 0", name="ck_journal_entries_line_positive"),
    )
    op.create_index("ix_journal_entries_run_account", "journal_entries", ["run_id", "account_id"])


def downgrade() -> None:
    op.drop_table("journal_entries")
    op.drop_table("journal_transactions")
