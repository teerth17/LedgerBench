"""Persistence for run-scoped invoices and their issuance links."""

from datetime import UTC, date, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    PrimaryKeyConstraint,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from ledgerbench.db.base import POSTGRES_WHITESPACE, Base
from ledgerbench.ledger.journal.models import JournalTransaction
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.simulator.models import Customer, Vendor

INVOICE_NUMBER_UNIQUE = "uq_invoices_run_number"


class InvoiceType(StrEnum):
    RECEIVABLE = "receivable"
    PAYABLE = "payable"


class InvoiceStatus(StrEnum):
    DRAFT = "draft"
    OPEN = "open"
    PARTIALLY_PAID = "partially_paid"
    PAID = "paid"


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_invoices"),
        UniqueConstraint("run_id", "id", name="uq_invoices_run_id"),
        UniqueConstraint("run_id", "invoice_number", name=INVOICE_NUMBER_UNIQUE),
        UniqueConstraint(
            "run_id", "journal_transaction_id", name="uq_invoices_run_issuance_journal"
        ),
        ForeignKeyConstraint(
            ["run_id", "customer_id"],
            [Customer.__table__.c.run_id, Customer.__table__.c.id],
            name="fk_invoices_run_customer",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["run_id", "vendor_id"],
            [Vendor.__table__.c.run_id, Vendor.__table__.c.id],
            name="fk_invoices_run_vendor",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["run_id", "journal_transaction_id"],
            [JournalTransaction.__table__.c.run_id, JournalTransaction.__table__.c.id],
            name="fk_invoices_run_journal",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            f"invoice_number <> '' AND invoice_number = btrim(invoice_number, {POSTGRES_WHITESPACE})",
            name="ck_invoices_number_nonblank_trimmed",
        ),
        CheckConstraint(
            f"btrim(description, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_invoices_description_nonblank",
        ),
        CheckConstraint("amount_cents > 0", name="ck_invoices_amount_positive"),
        CheckConstraint("currency = 'USD'", name="ck_invoices_currency"),
        CheckConstraint("due_date >= invoice_date", name="ck_invoices_date_order"),
        CheckConstraint(
            "(invoice_type = 'receivable' AND customer_id IS NOT NULL AND vendor_id IS NULL) OR "
            "(invoice_type = 'payable' AND vendor_id IS NOT NULL AND customer_id IS NULL)",
            name="ck_invoices_type_party",
        ),
        CheckConstraint(
            "(status = 'draft' AND issued_at IS NULL AND journal_transaction_id IS NULL) OR "
            "(status IN ('open', 'partially_paid', 'paid') "
            "AND issued_at IS NOT NULL AND journal_transaction_id IS NOT NULL)",
            name="ck_invoices_status_issuance",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(BenchmarkRun.__table__.c.id, name="fk_invoices_run", ondelete="RESTRICT"),
    )
    invoice_number: Mapped[str] = mapped_column(String(50))
    invoice_type: Mapped[InvoiceType] = mapped_column(
        Enum(
            InvoiceType,
            native_enum=False,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
        )
    )
    customer_id: Mapped[UUID | None] = mapped_column(Uuid)
    vendor_id: Mapped[UUID | None] = mapped_column(Uuid)
    description: Mapped[str] = mapped_column(Text)
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="USD", server_default="USD")
    status: Mapped[InvoiceStatus] = mapped_column(
        Enum(
            InvoiceStatus,
            native_enum=False,
            validate_strings=True,
            values_callable=lambda members: [member.value for member in members],
        ),
        default=InvoiceStatus.DRAFT,
        server_default=InvoiceStatus.DRAFT.value,
    )
    invoice_date: Mapped[date] = mapped_column(Date)
    due_date: Mapped[date] = mapped_column(Date)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), server_default=func.now()
    )
    issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    journal_transaction_id: Mapped[UUID | None] = mapped_column(Uuid)
