"""Create run-scoped ledger accounts table."""

import sqlalchemy as sa
from alembic import op

revision = "29db7f4b87d2"
down_revision = "81e72e5b6b9a"
branch_labels = None
depends_on = None

_WHITESPACE = (
    r"U&'\0009\000A\000B\000C\000D\001C\001D\001E\001F\0020\0085\00A0\1680\2000\2001"
    r"\2002\2003\2004\2005\2006\2007\2008\2009\200A\2028\2029\202F\205F\3000'"
)


def upgrade() -> None:
    op.create_table(
        "ledger_accounts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("code", sa.String(20), nullable=False),
        sa.Column("name", sa.String(150), nullable=False),
        sa.Column("account_type", sa.String(9), nullable=False),
        sa.Column("normal_balance", sa.String(6), nullable=False),
        sa.Column("currency", sa.String(3), server_default="USD", nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("id", name="pk_ledger_accounts"),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["benchmark_runs.id"],
            name="fk_ledger_accounts_run_id_benchmark_runs",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("run_id", "code", name="uq_ledger_accounts_run_id_code"),
        sa.UniqueConstraint("run_id", "id", name="uq_ledger_accounts_run_id_id"),
        sa.CheckConstraint(
            "account_type IN ('asset', 'liability', 'equity', 'revenue', 'expense')",
            name="ck_ledger_accounts_account_type",
        ),
        sa.CheckConstraint(
            "normal_balance IN ('debit', 'credit')",
            name="ck_ledger_accounts_normal_balance",
        ),
        sa.CheckConstraint(
            "((account_type IN ('asset', 'expense') AND normal_balance = 'debit') OR "
            "(account_type IN ('liability', 'equity', 'revenue') AND normal_balance = 'credit'))",
            name="ck_ledger_accounts_type_normal_balance",
        ),
        sa.CheckConstraint(
            f"btrim(code, {_WHITESPACE}) <> ''", name="ck_ledger_accounts_code_nonblank"
        ),
        sa.CheckConstraint(
            f"btrim(name, {_WHITESPACE}) <> ''", name="ck_ledger_accounts_name_nonblank"
        ),
        sa.CheckConstraint("currency = 'USD'", name="ck_ledger_accounts_currency"),
    )


def downgrade() -> None:
    op.drop_table("ledger_accounts")
