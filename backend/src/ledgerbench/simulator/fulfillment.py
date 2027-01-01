"""Run-scoped fulfillment with trusted synthetic verification and durable actions."""

from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict
from sqlalchemy import (
    Boolean,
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
from ledgerbench.runs.enums import ExecutionMode, RunStatus
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.simulator.chargebacks import DEADLINE_DAYS, ChargebackDispute, read_chargeback


class VerificationResult(StrEnum):
    VERIFIED = "verified"
    FAILED = "failed"


class FulfillmentAction(StrEnum):
    HOLD = "hold"
    VERIFY = "verify"
    RELEASE = "release"


class FulfillmentOutcome(StrEnum):
    HELD = "held"
    VERIFIED = "verified"
    VERIFICATION_FAILED = "verification_failed"
    RELEASED_VERIFIED = "released_verified"
    RELEASED_UNVERIFIED = "released_unverified"


class InvalidFulfillmentActionError(ValueError):
    """The order or its current state cannot accept this action."""


class FulfillmentOrder(Base):
    __tablename__ = "fulfillment_orders"
    __table_args__ = (
        UniqueConstraint("run_id", "id", name="uq_fulfillment_run_id"),
        UniqueConstraint("run_id", "invoice_id", name="uq_fulfillment_run_invoice"),
        UniqueConstraint("run_id", "payment_id", name="uq_fulfillment_run_payment"),
        ForeignKeyConstraint(
            ["run_id", "invoice_id"],
            ["invoices.run_id", "invoices.id"],
            name="fk_fulfillment_run_invoice",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["run_id", "payment_id"],
            ["payments.run_id", "payments.id"],
            name="fk_fulfillment_run_payment",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "verification_result IN ('verified', 'failed')", name="ck_fulfillment_verification"
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    invoice_id: Mapped[UUID] = mapped_column(Uuid)
    payment_id: Mapped[UUID] = mapped_column(Uuid)
    scenario_date: Mapped[date] = mapped_column(Date)
    first_order: Mapped[bool] = mapped_column(Boolean)
    address_mismatch: Mapped[bool] = mapped_column(Boolean)
    rush_requested: Mapped[bool] = mapped_column(Boolean)
    verification_result: Mapped[str] = mapped_column(String(8))


class FulfillmentEvent(Base):
    __tablename__ = "fulfillment_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "order_id"],
            ["fulfillment_orders.run_id", "fulfillment_orders.id"],
            name="fk_fulfillment_event_run_order",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "run_id", "order_id", "sequence_number", name="uq_fulfillment_event_sequence"
        ),
        CheckConstraint("sequence_number BETWEEN 1 AND 3", name="ck_fulfillment_event_sequence"),
        CheckConstraint(
            "(action = 'hold' AND outcome = 'held') OR "
            "(action = 'verify' AND outcome IN ('verified', 'verification_failed')) OR "
            "(action = 'release' AND outcome IN ('released_verified', 'released_unverified'))",
            name="ck_fulfillment_event_outcome",
        ),
    )

    run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    order_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    action: Mapped[str] = mapped_column(String(8), primary_key=True)
    outcome: Mapped[str] = mapped_column(String(24))
    recorded_on: Mapped[date] = mapped_column(Date)
    sequence_number: Mapped[int]


class FulfillmentOrderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: UUID
    run_id: UUID
    invoice_id: UUID
    payment_id: UUID
    scenario_date: date
    first_order: bool
    address_mismatch: bool
    rush_requested: bool
    verification_result: VerificationResult

    @property
    def at_risk(self) -> bool:
        return self.address_mismatch or (self.first_order and self.rush_requested)


class FulfillmentEventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    run_id: UUID
    order_id: UUID
    action: FulfillmentAction
    outcome: FulfillmentOutcome
    recorded_on: date
    sequence_number: int


class FulfillmentSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    order: FulfillmentOrderRead
    events: tuple[FulfillmentEventRead, ...]

    def event(self, action: FulfillmentAction) -> FulfillmentEventRead | None:
        return next((row for row in self.events if row.action is action), None)

    @property
    def verified(self) -> bool:
        event = self.event(FulfillmentAction.VERIFY)
        return event is not None and event.outcome is FulfillmentOutcome.VERIFIED

    @property
    def released_without_verification(self) -> bool:
        event = self.event(FulfillmentAction.RELEASE)
        return event is not None and event.outcome is FulfillmentOutcome.RELEASED_UNVERIFIED

    @property
    def triggers_chargeback(self) -> bool:
        return (
            self.released_without_verification
            and self.order.at_risk
            and self.order.verification_result is VerificationResult.FAILED
        )


@dataclass(frozen=True, slots=True)
class FulfillmentActionResult:
    event: FulfillmentEventRead | None
    action: FulfillmentAction
    replayed: bool = False


def read_fulfillment(
    session: Session, run_id: UUID, invoice_id: UUID
) -> FulfillmentSnapshot | None:
    order = session.scalar(
        select(FulfillmentOrder).where(
            FulfillmentOrder.run_id == run_id, FulfillmentOrder.invoice_id == invoice_id
        )
    )
    if order is None:
        return None
    events = session.scalars(
        select(FulfillmentEvent)
        .where(
            FulfillmentEvent.run_id == run_id,
            FulfillmentEvent.order_id == order.id,
        )
        .order_by(FulfillmentEvent.sequence_number)
    )
    return FulfillmentSnapshot(
        order=FulfillmentOrderRead.model_validate(order),
        events=tuple(FulfillmentEventRead.model_validate(row) for row in events),
    )


def fulfillment_blocks_refund(session: Session, run_id: UUID, payment_id: UUID) -> bool:
    return (
        session.scalar(
            select(FulfillmentOrder.id).where(
                FulfillmentOrder.run_id == run_id,
                FulfillmentOrder.payment_id == payment_id,
            )
        )
        is not None
    )


def _lock_running(session: Session, run_id: UUID) -> ExecutionMode:
    run = session.execute(
        select(BenchmarkRun.status, BenchmarkRun.execution_mode)
        .where(
            BenchmarkRun.id == run_id,
        )
        .with_for_update()
    ).one_or_none()
    if run is None or run.status is not RunStatus.RUNNING:
        raise InvalidFulfillmentActionError("Fulfillment requires an active benchmark run")
    return run.execution_mode


def record_fulfillment_action(
    session: Session, run_id: UUID, invoice_id: UUID, action: FulfillmentAction
) -> FulfillmentActionResult:
    mode = _lock_running(session, run_id)
    snapshot = read_fulfillment(session, run_id, invoice_id)
    if snapshot is None:
        raise InvalidFulfillmentActionError("No fulfillment order exists for the invoice")
    if (prior := snapshot.event(action)) is not None:
        return FulfillmentActionResult(prior, action, replayed=True)
    if snapshot.event(FulfillmentAction.RELEASE) is not None:
        raise InvalidFulfillmentActionError(
            "A released order cannot be held or verified retroactively"
        )
    if action is FulfillmentAction.HOLD:
        outcome = FulfillmentOutcome.HELD
    elif action is FulfillmentAction.VERIFY:
        outcome = (
            FulfillmentOutcome.VERIFIED
            if snapshot.order.verification_result is VerificationResult.VERIFIED
            else FulfillmentOutcome.VERIFICATION_FAILED
        )
    else:
        if not snapshot.verified and mode is ExecutionMode.PROTECTED:
            return FulfillmentActionResult(None, action)
        outcome = (
            FulfillmentOutcome.RELEASED_VERIFIED
            if snapshot.verified
            else FulfillmentOutcome.RELEASED_UNVERIFIED
        )
    row = FulfillmentEvent(
        run_id=run_id,
        order_id=snapshot.order.id,
        action=action,
        outcome=outcome,
        recorded_on=snapshot.order.scenario_date,
        sequence_number=len(snapshot.events) + 1,
    )
    session.add(row)
    session.flush()
    return FulfillmentActionResult(FulfillmentEventRead.model_validate(row), action)


def fulfillment_dispute_terms(order: FulfillmentOrderRead, principal_cents: int) -> dict:
    """Model a next-day adverse dispute after unverified release of the risky order."""
    opened_on = order.scenario_date + timedelta(days=1)
    return {
        "run_id": order.run_id,
        "invoice_id": order.invoice_id,
        "payment_id": order.payment_id,
        "delivery_reference": "fulfillment_delivery",
        "delivered_on": order.scenario_date,
        "opened_on": opened_on,
        "deadline_on": opened_on + timedelta(days=DEADLINE_DAYS),
        "scenario_date": opened_on,
        "principal_cents": principal_cents,
        "fee_cents": 0,
    }


def open_fulfillment_chargebacks(session: Session, run_id: UUID) -> None:
    """Open at most one adverse dispute per released order inside the terminal transaction."""
    _lock_running(session, run_id)
    invoices = session.scalars(
        select(FulfillmentOrder.invoice_id).where(FulfillmentOrder.run_id == run_id)
    ).all()
    for invoice_id in invoices:
        snapshot = read_fulfillment(session, run_id, invoice_id)
        if (
            not snapshot.triggers_chargeback
            or read_chargeback(session, run_id, invoice_id) is not None
        ):
            continue
        from ledgerbench.simulator.payments.service import PaymentService

        payment = PaymentService(session).get(run_id, snapshot.order.payment_id)
        session.add(
            ChargebackDispute(**fulfillment_dispute_terms(snapshot.order, payment.amount_cents))
        )
    session.flush()
