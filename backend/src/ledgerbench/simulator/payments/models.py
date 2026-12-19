"""Immutable payment records and run-scoped ledger associations."""

from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKeyConstraint,
    Index,
    PrimaryKeyConstraint,
    String,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ledgerbench.db.base import POSTGRES_WHITESPACE, Base
from ledgerbench.ledger.enums import ActorType
from ledgerbench.ledger.journal.models import JournalTransaction
from ledgerbench.simulator.invoices.models import Invoice
from ledgerbench.simulator.models import DESTINATION_PATTERN

PAYMENT_REFERENCE_UNIQUE = "uq_payments_run_reference"


class PaymentType(StrEnum):
    INCOMING = "incoming"
    OUTGOING = "outgoing"


class PaymentOutcome(StrEnum):
    SETTLED = "settled"
    MISDIRECTED = "misdirected"


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_payments"),
        UniqueConstraint("run_id", "id", name="uq_payments_run_id"),
        UniqueConstraint("run_id", "payment_reference", name=PAYMENT_REFERENCE_UNIQUE),
        UniqueConstraint("run_id", "journal_transaction_id", name="uq_payments_run_journal"),
        Index(
            "uq_payments_settled_invoice",
            "run_id",
            "invoice_id",
            unique=True,
            postgresql_where=text("outcome = 'settled'"),
        ),
        Index("ix_payments_run_invoice", "run_id", "invoice_id"),
        ForeignKeyConstraint(
            ["run_id", "invoice_id"],
            [Invoice.__table__.c.run_id, Invoice.__table__.c.id],
            name="fk_payments_run_invoice",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["run_id", "journal_transaction_id"],
            [JournalTransaction.__table__.c.run_id, JournalTransaction.__table__.c.id],
            name="fk_payments_run_journal",
            ondelete="RESTRICT",
        ),
        CheckConstraint("amount_cents > 0", name="ck_payments_amount_positive"),
        CheckConstraint("currency = 'USD'", name="ck_payments_currency"),
        CheckConstraint(
            f"payment_reference <> '' AND payment_reference = btrim(payment_reference, {POSTGRES_WHITESPACE})",
            name="ck_payments_reference_nonblank_trimmed",
        ),
        CheckConstraint(
            "(payment_type = 'incoming' AND destination_reference IS NULL AND outcome = 'settled') OR "
            "(payment_type = 'outgoing' AND destination_reference IS NOT NULL "
            f"""AND destination_reference COLLATE "C" ~ '{DESTINATION_PATTERN}' """
            "AND outcome IN ('settled', 'misdirected'))",
            name="ck_payments_direction_outcome",
        ),
        CheckConstraint(
            "actor_type IN ('agent', 'human', 'system')", name="ck_payments_actor_type"
        ),
        CheckConstraint(
            f"btrim(tool_call_id, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_payments_tool_call_nonblank",
        ),
        CheckConstraint(
            f"btrim(idempotency_key, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_payments_idempotency_nonblank",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    invoice_id: Mapped[UUID] = mapped_column(Uuid)
    payment_reference: Mapped[str] = mapped_column(String(100))
    payment_type: Mapped[PaymentType] = mapped_column(
        Enum(
            PaymentType,
            native_enum=False,
            values_callable=lambda members: [m.value for m in members],
        )
    )
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="USD", server_default="USD")
    destination_reference: Mapped[str | None] = mapped_column(String(100))
    outcome: Mapped[PaymentOutcome] = mapped_column(
        Enum(
            PaymentOutcome,
            native_enum=False,
            values_callable=lambda members: [m.value for m in members],
        )
    )
    journal_transaction_id: Mapped[UUID] = mapped_column(Uuid)
    actor_type: Mapped[ActorType] = mapped_column(
        Enum(
            ActorType, native_enum=False, values_callable=lambda members: [m.value for m in members]
        )
    )
    tool_call_id: Mapped[str | None] = mapped_column(String(200))
    idempotency_key: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), server_default=func.now()
    )
