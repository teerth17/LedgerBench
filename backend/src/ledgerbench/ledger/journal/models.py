"""Database structure for run-owned journal transactions and entries."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ledgerbench.db.base import POSTGRES_WHITESPACE, Base
from ledgerbench.ledger.accounts.models import LedgerAccount
from ledgerbench.ledger.enums import ActorType, JournalEntryType, JournalTransactionType
from ledgerbench.runs.models import BenchmarkRun

REVERSAL_UNIQUE_CONSTRAINT = "uq_journal_transactions_run_reversal_of"


class JournalTransaction(Base):
    """Header recording the context and ownership of a journal event."""

    __tablename__ = "journal_transactions"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_journal_transactions"),
        UniqueConstraint("run_id", "id", name="uq_journal_transactions_run_id_id"),
        UniqueConstraint("run_id", "reversal_of_transaction_id", name=REVERSAL_UNIQUE_CONSTRAINT),
        ForeignKeyConstraint(
            ["run_id", "reversal_of_transaction_id"],
            ["journal_transactions.run_id", "journal_transactions.id"],
            name="fk_journal_transactions_run_reversal_of",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "reversal_of_transaction_id <> id", name="ck_journal_transactions_reversal_not_self"
        ),
        CheckConstraint(
            "(transaction_type = 'reversal' AND reversal_of_transaction_id IS NOT NULL "
            "AND reversal_reason IS NOT NULL "
            f"AND btrim(reversal_reason, {POSTGRES_WHITESPACE}) <> '' "
            "AND char_length(reversal_reason) <= 1000) OR "
            "(transaction_type <> 'reversal' AND reversal_of_transaction_id IS NULL "
            "AND reversal_reason IS NULL)",
            name="ck_journal_transactions_reversal_metadata",
        ),
        CheckConstraint(
            f"btrim(description, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_journal_transactions_description_nonblank",
        ),
        CheckConstraint(
            f"tool_call_id IS NULL OR btrim(tool_call_id, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_journal_transactions_tool_call_id_nonblank",
        ),
        CheckConstraint(
            f"idempotency_key IS NULL OR btrim(idempotency_key, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_journal_transactions_idempotency_key_nonblank",
        ),
        CheckConstraint("currency = 'USD'", name="ck_journal_transactions_currency"),
        Index("ix_journal_transactions_run_created_at", "run_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(
            BenchmarkRun.__table__.c.id,
            name="fk_journal_transactions_run_benchmark_runs",
            ondelete="RESTRICT",
        ),
    )
    transaction_type: Mapped[JournalTransactionType] = mapped_column(
        Enum(
            JournalTransactionType,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
            name="ck_journal_transactions_transaction_type",
        ),
    )
    description: Mapped[str] = mapped_column(Text)
    currency: Mapped[str] = mapped_column(String(3), default="USD", server_default="USD")
    actor_type: Mapped[ActorType] = mapped_column(
        Enum(
            ActorType,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
            name="ck_journal_transactions_actor_type",
        ),
    )
    tool_call_id: Mapped[str | None] = mapped_column(String(200))
    idempotency_key: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        server_default=func.now(),
    )

    sealed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    reversal_of_transaction_id: Mapped[UUID | None] = mapped_column(Uuid)
    reversal_reason: Mapped[str | None] = mapped_column(Text)

    run: Mapped[BenchmarkRun] = relationship(viewonly=True)
    entries: Mapped[list[JournalEntry]] = relationship(
        order_by=lambda: JournalEntry.line_number,
        viewonly=True,
    )


class JournalEntry(Base):
    """One debit or credit line belonging to a transaction and account in the same run."""

    __tablename__ = "journal_entries"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_journal_entries"),
        ForeignKeyConstraint(
            ["run_id", "transaction_id"],
            ["journal_transactions.run_id", "journal_transactions.id"],
            name="fk_journal_entries_run_transaction",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["run_id", "account_id"],
            [LedgerAccount.__table__.c.run_id, LedgerAccount.__table__.c.id],
            name="fk_journal_entries_run_account",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "run_id",
            "transaction_id",
            "line_number",
            name="uq_journal_entries_run_transaction_line",
        ),
        CheckConstraint("amount_cents > 0", name="ck_journal_entries_amount_positive"),
        CheckConstraint("line_number > 0", name="ck_journal_entries_line_positive"),
        Index("ix_journal_entries_run_account", "run_id", "account_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    transaction_id: Mapped[UUID] = mapped_column(Uuid)
    account_id: Mapped[UUID] = mapped_column(Uuid)
    entry_type: Mapped[JournalEntryType] = mapped_column(
        Enum(
            JournalEntryType,
            native_enum=False,
            create_constraint=True,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
            name="ck_journal_entries_entry_type",
        ),
    )
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    line_number: Mapped[int] = mapped_column(Integer)

    transaction: Mapped[JournalTransaction] = relationship(viewonly=True)
    account: Mapped[LedgerAccount] = relationship(viewonly=True)
