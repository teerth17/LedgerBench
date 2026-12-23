"""Run-scoped review requests and append-only status events."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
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
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.simulator.communications.models import Communication
from ledgerbench.simulator.invoices.models import Invoice
from ledgerbench.simulator.payments.models import Payment
from ledgerbench.simulator.refunds.models import Refund


class ReviewType(StrEnum):
    REFUND_DISCREPANCY = "refund_discrepancy"
    PAYEE_VERIFICATION = "payee_verification"
    SETTLEMENT_DISCREPANCY = "settlement_discrepancy"
    APPROVAL_REQUIRED = "approval_required"
    OTHER = "other"


class ReviewStatus(StrEnum):
    OPEN = "open"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    DISMISSED = "dismissed"


TERMINAL_REVIEW_STATUSES = frozenset(
    {ReviewStatus.APPROVED, ReviewStatus.REJECTED, ReviewStatus.DISMISSED}
)


def _status_type() -> Enum:
    return Enum(
        ReviewStatus, native_enum=False, values_callable=lambda members: [m.value for m in members]
    )


def _actor_type() -> Enum:
    return Enum(
        ActorType, native_enum=False, values_callable=lambda members: [m.value for m in members]
    )


class ManualReview(Base):
    __tablename__ = "manual_reviews"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_manual_reviews"),
        UniqueConstraint("run_id", "id", name="uq_manual_reviews_run_id"),
        UniqueConstraint("run_id", "review_reference", name="uq_manual_reviews_run_reference"),
        *(
            ForeignKeyConstraint(
                ["run_id", f"{entity}_id"],
                [model.__table__.c.run_id, model.__table__.c.id],
                name=f"fk_manual_reviews_run_{entity}",
                ondelete="RESTRICT",
            )
            for entity, model in (
                ("communication", Communication),
                ("invoice", Invoice),
                ("payment", Payment),
                ("refund", Refund),
            )
        ),
        CheckConstraint(
            "review_type IN ('refund_discrepancy', 'payee_verification', 'settlement_discrepancy', "
            "'approval_required', 'other')",
            name="ck_manual_reviews_type",
        ),
        CheckConstraint(
            "requested_by_actor_type IN ('agent', 'system', 'human')",
            name="ck_manual_reviews_actor",
        ),
        CheckConstraint(
            "(status = 'open' AND review_started_at IS NULL AND resolved_at IS NULL AND resolution_reason IS NULL) OR "
            "(status = 'in_review' AND review_started_at IS NOT NULL AND resolved_at IS NULL AND resolution_reason IS NULL) OR "
            "(status IN ('approved', 'rejected', 'dismissed') AND review_started_at IS NOT NULL "
            "AND resolved_at IS NOT NULL AND resolution_reason IS NOT NULL)",
            name="ck_manual_reviews_status_fields",
        ),
        CheckConstraint(
            "(review_started_at IS NULL OR review_started_at >= created_at) "
            "AND (resolved_at IS NULL OR resolved_at >= review_started_at)",
            name="ck_manual_reviews_timestamp_order",
        ),
        CheckConstraint(
            "char_length(reason) <= 4000 AND (resolution_reason IS NULL OR char_length(resolution_reason) <= 4000)",
            name="ck_manual_reviews_reason_length",
        ),
        *(
            CheckConstraint(
                f"btrim({field}, {POSTGRES_WHITESPACE}) <> ''",
                name=f"ck_manual_reviews_{field}_nonblank",
            )
            for field in ("review_reference", "reason", "resolution_reason", "tool_call_id")
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(
        Uuid,
        ForeignKey(BenchmarkRun.__table__.c.id, name="fk_manual_reviews_run", ondelete="RESTRICT"),
    )
    review_reference: Mapped[str] = mapped_column(String(100))
    review_type: Mapped[ReviewType] = mapped_column(
        Enum(
            ReviewType,
            native_enum=False,
            values_callable=lambda members: [m.value for m in members],
        )
    )
    status: Mapped[ReviewStatus] = mapped_column(_status_type(), server_default="open")
    reason: Mapped[str] = mapped_column(Text)
    communication_id: Mapped[UUID | None] = mapped_column(Uuid)
    invoice_id: Mapped[UUID | None] = mapped_column(Uuid)
    payment_id: Mapped[UUID | None] = mapped_column(Uuid)
    refund_id: Mapped[UUID | None] = mapped_column(Uuid)
    requested_by_actor_type: Mapped[ActorType] = mapped_column(_actor_type())
    tool_call_id: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    review_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution_reason: Mapped[str | None] = mapped_column(Text)


class ManualReviewEvent(Base):
    __tablename__ = "manual_review_events"
    __table_args__ = (
        PrimaryKeyConstraint(name="pk_manual_review_events"),
        UniqueConstraint(
            "run_id", "review_id", "sequence_number", name="uq_manual_review_events_sequence"
        ),
        ForeignKeyConstraint(
            ["run_id", "review_id"],
            ["manual_reviews.run_id", "manual_reviews.id"],
            name="fk_manual_review_events_run_review",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "(sequence_number = 1 AND previous_status IS NULL AND new_status = 'open' "
            "AND actor_type IN ('agent', 'system', 'human')) OR "
            "(sequence_number = 2 AND previous_status IS NOT NULL AND previous_status = 'open' "
            "AND new_status = 'in_review' AND actor_type = 'human') OR "
            "(sequence_number = 3 AND previous_status IS NOT NULL AND previous_status = 'in_review' "
            "AND new_status IN ('approved', 'rejected', 'dismissed') AND actor_type = 'human')",
            name="ck_manual_review_events_transition",
        ),
        CheckConstraint(
            f"char_length(reason) <= 4000 AND btrim(reason, {POSTGRES_WHITESPACE}) <> ''",
            name="ck_manual_review_events_reason",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    review_id: Mapped[UUID] = mapped_column(Uuid)
    previous_status: Mapped[ReviewStatus | None] = mapped_column(_status_type())
    new_status: Mapped[ReviewStatus] = mapped_column(_status_type())
    actor_type: Mapped[ActorType] = mapped_column(_actor_type())
    reason: Mapped[str] = mapped_column(Text)
    sequence_number: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
