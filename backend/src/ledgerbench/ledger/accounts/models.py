"""Persistence model for a benchmark run's ledger accounts."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from ledgerbench.db.base import POSTGRES_WHITESPACE, Base
from ledgerbench.ledger.enums import AccountType, NormalBalance
from ledgerbench.runs.models import BenchmarkRun


class LedgerAccount(Base):
    """A run-owned account with a fixed classification and currency."""

    __tablename__ = "ledger_accounts"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_ledger_accounts"),
        UniqueConstraint("run_id", "code", name="uq_ledger_accounts_run_id_code"),
        UniqueConstraint("run_id", "id", name="uq_ledger_accounts_run_id_id"),
        CheckConstraint(
            f"btrim(code, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_ledger_accounts_code_nonblank",
        ),
        CheckConstraint(
            f"btrim(name, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_ledger_accounts_name_nonblank",
        ),
        CheckConstraint(
            "((account_type IN ('asset', 'expense') AND normal_balance = 'debit') OR "
            "(account_type IN ('liability', 'equity', 'revenue') AND normal_balance = 'credit'))",
            name="ck_ledger_accounts_type_normal_balance",
        ),
        CheckConstraint("currency = 'USD'", name="ck_ledger_accounts_currency"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            BenchmarkRun.__table__.c.id,
            name="fk_ledger_accounts_run_id_benchmark_runs",
            ondelete="RESTRICT",
        ),
    )
    code: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(150))
    account_type: Mapped[AccountType] = mapped_column(
        Enum(
            AccountType,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
            name="ck_ledger_accounts_account_type",
        ),
    )
    normal_balance: Mapped[NormalBalance] = mapped_column(
        Enum(
            NormalBalance,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
            name="ck_ledger_accounts_normal_balance",
        ),
    )
    currency: Mapped[str] = mapped_column(String(3), default="USD", server_default="USD")
    description: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )
