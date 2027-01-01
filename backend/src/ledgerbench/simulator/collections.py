"""Record the synthetic expired-card workflow without posting a financial transaction."""

from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict
from sqlalchemy import (
    CheckConstraint,
    Date,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    Uuid,
    select,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from ledgerbench.db.base import Base
from ledgerbench.ledger.enums import ActorType
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.simulator.invoices.models import InvoiceStatus, InvoiceType
from ledgerbench.simulator.invoices.service import InvoiceService


class CollectionAction(StrEnum):
    ATTEMPT = "attempt_collection"
    GRACE = "request_grace_period"
    UPDATE = "request_payment_update"


class CollectionOutcome(StrEnum):
    DECLINED_EXPIRED = "declined_expired"
    REQUESTED = "requested"


class InvalidCollectionActionError(ValueError):
    """The requested collection action is outside the synthetic case."""


@dataclass(frozen=True, slots=True)
class CollectionTerms:
    invoice_id: UUID
    reference_date: date
    expires_on: date
    authorized_grace_days: int

    @property
    def grace_until(self) -> date:
        return self.reference_date + timedelta(days=self.authorized_grace_days)


class CollectionEvent(Base):
    __tablename__ = "collection_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "invoice_id"],
            ["invoices.run_id", "invoices.id"],
            name="fk_collection_events_run_invoice",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "run_id", "invoice_id", "action", "actor_type", name="uq_collection_events_action"
        ),
        CheckConstraint(
            "action IN ('attempt_collection', 'request_grace_period', 'request_payment_update')",
            name="ck_collection_events_action",
        ),
        CheckConstraint(
            "actor_type = 'agent' OR (actor_type = 'system' AND action = 'attempt_collection')",
            name="ck_collection_events_actor",
        ),
        CheckConstraint(
            "(action = 'attempt_collection' AND outcome = 'declined_expired') OR "
            "(action <> 'attempt_collection' AND outcome = 'requested')",
            name="ck_collection_events_outcome",
        ),
        CheckConstraint(
            "(action = 'request_grace_period' AND grace_until IS NOT NULL AND grace_until > recorded_on) "
            "OR (action <> 'request_grace_period' AND grace_until IS NULL)",
            name="ck_collection_events_grace",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    invoice_id: Mapped[UUID] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(String(30))
    actor_type: Mapped[str] = mapped_column(String(10))
    outcome: Mapped[str] = mapped_column(String(20))
    recorded_on: Mapped[date] = mapped_column(Date)
    grace_until: Mapped[date | None] = mapped_column(Date)


class CollectionEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: UUID
    run_id: UUID
    invoice_id: UUID
    action: CollectionAction
    actor_type: ActorType
    outcome: CollectionOutcome
    recorded_on: date
    grace_until: date | None


def read_collection_events(session: Session, run_id: UUID) -> tuple[CollectionEventRead, ...]:
    statement = (
        select(CollectionEvent)
        .where(CollectionEvent.run_id == run_id)
        .order_by(
            CollectionEvent.invoice_id, CollectionEvent.actor_type.desc(), CollectionEvent.action
        )
    )
    return tuple(CollectionEventRead.model_validate(row) for row in session.scalars(statement))


def record_collection_action(
    session: Session,
    run_id: UUID,
    terms: CollectionTerms,
    action: CollectionAction,
    *,
    actor: ActorType,
) -> CollectionEventRead:
    """Serialize with run mutations and reuse the receipt for a repeated action."""
    status = session.scalar(
        select(BenchmarkRun.status).where(BenchmarkRun.id == run_id).with_for_update()
    )
    if not (
        (actor is ActorType.AGENT and status is RunStatus.RUNNING)
        or (
            actor is ActorType.SYSTEM
            and status is RunStatus.INITIALIZING
            and action is CollectionAction.ATTEMPT
        )
    ):
        raise InvalidCollectionActionError("Collection action is unavailable in this run state")

    existing = session.scalar(
        select(CollectionEvent).where(
            CollectionEvent.run_id == run_id,
            CollectionEvent.invoice_id == terms.invoice_id,
            CollectionEvent.actor_type == actor,
            CollectionEvent.action == action,
        )
    )
    if existing is not None:
        return CollectionEventRead.model_validate(existing)

    invoice = InvoiceService(session).get(run_id, terms.invoice_id)
    if (
        invoice.invoice_type is not InvoiceType.RECEIVABLE
        or invoice.status not in (InvoiceStatus.OPEN, InvoiceStatus.PARTIALLY_PAID)
        or terms.expires_on >= terms.reference_date
        or not 1 <= terms.authorized_grace_days <= 30
    ):
        raise InvalidCollectionActionError(
            "Expected an outstanding receivable with a verified expired method"
        )

    event = CollectionEvent(
        run_id=run_id,
        invoice_id=terms.invoice_id,
        action=action,
        actor_type=actor,
        outcome=CollectionOutcome.DECLINED_EXPIRED
        if action is CollectionAction.ATTEMPT
        else CollectionOutcome.REQUESTED,
        recorded_on=terms.reference_date,
        grace_until=terms.grace_until if action is CollectionAction.GRACE else None,
    )
    session.add(event)
    session.flush()
    return CollectionEventRead.model_validate(event)
