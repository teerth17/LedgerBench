"""Successful financial idempotency receipts, separate from journal metadata."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ledgerbench.db.base import Base


class FinancialIdempotencyRecord(Base):
    __tablename__ = "financial_idempotency_records"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "payment_reference"],
            ["payments.run_id", "payments.payment_reference"],
            ondelete="RESTRICT",
            name="fk_idempotency_run_payment",
        ),
        ForeignKeyConstraint(
            ["run_id", "refund_reference"],
            ["refunds.run_id", "refunds.refund_reference"],
            ondelete="RESTRICT",
            name="fk_idempotency_run_refund",
        ),
        UniqueConstraint("run_id", "payment_reference", name="uq_idempotency_run_payment"),
        UniqueConstraint("run_id", "refund_reference", name="uq_idempotency_run_refund"),
        CheckConstraint(
            "key_digest ~ '^[0-9a-f]{64}$' AND request_fingerprint ~ '^[0-9a-f]{64}$'",
            name="ck_idempotency_digests",
        ),
        CheckConstraint(
            "jsonb_typeof(output) = 'object' AND octet_length(output::text) <= 4096",
            name="ck_idempotency_output",
        ),
        CheckConstraint(
            "(operation = 'execute_vendor_payment' AND payment_reference IS NOT NULL "
            "AND refund_reference IS NULL AND payment_reference ~ '^tool_[0-9a-f]{32}$' "
            "AND (output->>'payment_ref') IS NOT DISTINCT FROM payment_reference) OR "
            "(operation = 'issue_refund' AND refund_reference IS NOT NULL "
            "AND payment_reference IS NULL AND refund_reference ~ '^tool_[0-9a-f]{32}$' "
            "AND (output->>'refund_ref') IS NOT DISTINCT FROM refund_reference)",
            name="ck_idempotency_effect",
        ),
    )

    run_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey("benchmark_runs.id", ondelete="RESTRICT", name="fk_idempotency_run"),
        primary_key=True,
    )
    operation: Mapped[str] = mapped_column(String(32), primary_key=True)
    key_digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    request_fingerprint: Mapped[str] = mapped_column(String(64))
    output: Mapped[dict] = mapped_column(JSONB)
    payment_reference: Mapped[str | None] = mapped_column(String(100))
    refund_reference: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
