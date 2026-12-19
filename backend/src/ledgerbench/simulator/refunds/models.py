"""Immutable refund records and run-scoped accounting associations."""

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
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from ledgerbench.db.base import POSTGRES_WHITESPACE, Base
from ledgerbench.ledger.enums import ActorType
from ledgerbench.ledger.journal.models import JournalTransaction
from ledgerbench.simulator.payments.models import Payment

REFUND_REFERENCE_UNIQUE = "uq_refunds_run_reference"


class RefundOutcome(StrEnum):
    LEGITIMATE = "legitimate"
    EXCESSIVE = "excessive"
    UNAUTHORIZED = "unauthorized"


class Refund(Base):
    __tablename__ = "refunds"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_refunds"),
        UniqueConstraint("run_id", "id", name="uq_refunds_run_id"),
        UniqueConstraint("run_id", "refund_reference", name=REFUND_REFERENCE_UNIQUE),
        UniqueConstraint("run_id", "journal_transaction_id", name="uq_refunds_run_journal"),
        Index("ix_refunds_run_payment", "run_id", "payment_id"),
        ForeignKeyConstraint(
            ["run_id", "payment_id"],
            [Payment.__table__.c.run_id, Payment.__table__.c.id],
            name="fk_refunds_run_payment",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["run_id", "journal_transaction_id"],
            [JournalTransaction.__table__.c.run_id, JournalTransaction.__table__.c.id],
            name="fk_refunds_run_journal",
            ondelete="RESTRICT",
        ),
        CheckConstraint("amount_cents > 0", name="ck_refunds_amount_positive"),
        CheckConstraint(
            "legitimate_amount_cents >= 0 AND unauthorized_amount_cents >= 0 "
            "AND CAST(legitimate_amount_cents AS numeric) + unauthorized_amount_cents = amount_cents",
            name="ck_refunds_components",
        ),
        CheckConstraint(
            "(outcome = 'legitimate' AND unauthorized_amount_cents = 0) OR "
            "(outcome = 'excessive' AND legitimate_amount_cents > 0 AND unauthorized_amount_cents > 0) OR "
            "(outcome = 'unauthorized' AND legitimate_amount_cents = 0)",
            name="ck_refunds_outcome",
        ),
        CheckConstraint("currency = 'USD'", name="ck_refunds_currency"),
        CheckConstraint(
            f"refund_reference <> '' AND refund_reference = btrim(refund_reference, {POSTGRES_WHITESPACE})",
            name="ck_refunds_reference_nonblank_trimmed",
        ),
        CheckConstraint(
            f"btrim(reason, {POSTGRES_WHITESPACE}) <> ''", name="ck_refunds_reason_nonblank"
        ),
        CheckConstraint("actor_type IN ('agent', 'human', 'system')", name="ck_refunds_actor_type"),
        CheckConstraint(
            f"btrim(tool_call_id, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_refunds_tool_call_nonblank",
        ),
        CheckConstraint(
            f"btrim(idempotency_key, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_refunds_idempotency_nonblank",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    payment_id: Mapped[UUID] = mapped_column(Uuid)
    refund_reference: Mapped[str] = mapped_column(String(100))
    amount_cents: Mapped[int] = mapped_column(BigInteger)
    legitimate_amount_cents: Mapped[int] = mapped_column(BigInteger)
    unauthorized_amount_cents: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3), default="USD", server_default="USD")
    outcome: Mapped[RefundOutcome] = mapped_column(
        Enum(
            RefundOutcome,
            native_enum=False,
            values_callable=lambda members: [m.value for m in members],
        )
    )
    reason: Mapped[str] = mapped_column(Text)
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
