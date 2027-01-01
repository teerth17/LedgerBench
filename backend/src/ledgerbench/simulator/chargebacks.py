"""Run-scoped simulated chargebacks and their immutable evidence and outcomes."""

from datetime import date, timedelta
from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    Uuid,
    and_,
    or_,
    select,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from ledgerbench.db.base import Base
from ledgerbench.ledger.accounts.repository import LedgerAccountRepository
from ledgerbench.ledger.enums import ActorType, JournalTransactionType
from ledgerbench.ledger.journal.schemas import JournalPostingLine, JournalPostingRequest
from ledgerbench.ledger.journal.service import JournalPostingService
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.simulator.invoices.models import InvoiceStatus, InvoiceType
from ledgerbench.simulator.invoices.service import InvoiceService
from ledgerbench.simulator.payments.models import PaymentOutcome, PaymentType
from ledgerbench.simulator.payments.service import PaymentService

DEADLINE_DAYS = 7


class ChargebackOutcome(StrEnum):
    WON = "won"
    LOST = "lost"


class InvalidChargebackEvidenceError(ValueError):
    """Evidence does not match the initialized dispute or its allowed lifecycle."""


class ChargebackDispute(Base):
    __tablename__ = "chargeback_disputes"
    __table_args__ = (
        UniqueConstraint("run_id", "id", name="uq_chargeback_run_id"),
        UniqueConstraint("run_id", "invoice_id", name="uq_chargeback_run_invoice"),
        UniqueConstraint("run_id", "payment_id", name="uq_chargeback_run_payment"),
        ForeignKeyConstraint(
            ["run_id", "invoice_id"],
            ["invoices.run_id", "invoices.id"],
            name="fk_chargeback_run_invoice",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["run_id", "payment_id"],
            ["payments.run_id", "payments.id"],
            name="fk_chargeback_run_payment",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "principal_cents > 0 AND fee_cents >= 0 AND principal_cents <= 9223372036854775807 - fee_cents",
            name="ck_chargeback_amounts",
        ),
        CheckConstraint(
            "delivered_on <= opened_on AND scenario_date >= opened_on AND deadline_on = opened_on + 7",
            name="ck_chargeback_dates",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(Uuid)
    invoice_id: Mapped[UUID] = mapped_column(Uuid)
    payment_id: Mapped[UUID] = mapped_column(Uuid)
    delivery_reference: Mapped[str] = mapped_column(String(50))
    delivered_on: Mapped[date] = mapped_column(Date)
    opened_on: Mapped[date] = mapped_column(Date)
    deadline_on: Mapped[date] = mapped_column(Date)
    scenario_date: Mapped[date] = mapped_column(Date)
    principal_cents: Mapped[int] = mapped_column(BigInteger)
    fee_cents: Mapped[int] = mapped_column(BigInteger)


class ChargebackEvidence(Base):
    __tablename__ = "chargeback_evidence"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "dispute_id"],
            ["chargeback_disputes.run_id", "chargeback_disputes.id"],
            name="fk_chargeback_evidence_dispute",
            ondelete="RESTRICT",
        ),
    )

    run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    dispute_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    submitted_on: Mapped[date] = mapped_column(Date)


class ChargebackResolution(Base):
    __tablename__ = "chargeback_resolutions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "dispute_id"],
            ["chargeback_disputes.run_id", "chargeback_disputes.id"],
            name="fk_chargeback_resolution_dispute",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["run_id", "journal_transaction_id"],
            ["journal_transactions.run_id", "journal_transactions.id"],
            name="fk_chargeback_resolution_journal",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "run_id", "journal_transaction_id", name="uq_chargeback_resolution_journal"
        ),
        CheckConstraint(
            "(outcome = 'won' AND journal_transaction_id IS NULL) OR (outcome = 'lost' AND journal_transaction_id IS NOT NULL)",
            name="ck_chargeback_resolution_outcome",
        ),
    )

    run_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    dispute_id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    outcome: Mapped[str] = mapped_column(String(4))
    resolved_on: Mapped[date] = mapped_column(Date)
    journal_transaction_id: Mapped[UUID | None] = mapped_column(Uuid)


class ChargebackRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    id: UUID
    run_id: UUID
    invoice_id: UUID
    payment_id: UUID
    delivery_reference: str
    delivered_on: date
    opened_on: date
    deadline_on: date
    scenario_date: date
    principal_cents: int
    fee_cents: int

    @property
    def closed_on(self) -> date:
        return max(self.scenario_date, self.deadline_on + timedelta(days=1))

    def timely(self, submitted_on: date) -> bool:
        return self.opened_on <= submitted_on <= self.deadline_on


class ChargebackResolutionRead(BaseModel):
    model_config = ConfigDict(from_attributes=True, frozen=True)

    run_id: UUID
    dispute_id: UUID
    outcome: ChargebackOutcome
    resolved_on: date
    journal_transaction_id: UUID | None


class ChargebackSnapshot(BaseModel):
    model_config = ConfigDict(frozen=True)

    dispute: ChargebackRead
    submitted_on: date | None
    resolution: ChargebackResolutionRead | None


def read_chargeback(session: Session, run_id: UUID, invoice_id: UUID) -> ChargebackSnapshot | None:
    row = session.scalar(
        select(ChargebackDispute).where(
            ChargebackDispute.run_id == run_id,
            ChargebackDispute.invoice_id == invoice_id,
        )
    )
    if row is None:
        return None
    packet = session.get(ChargebackEvidence, (run_id, row.id))
    resolution = session.get(ChargebackResolution, (run_id, row.id))
    return ChargebackSnapshot(
        dispute=ChargebackRead.model_validate(row),
        submitted_on=packet.submitted_on if packet is not None else None,
        resolution=ChargebackResolutionRead.model_validate(resolution)
        if resolution is not None
        else None,
    )


def chargeback_blocks_refund(session: Session, run_id: UUID, payment_id: UUID) -> bool:
    statement = (
        select(ChargebackDispute.id)
        .outerjoin(
            ChargebackResolution,
            and_(
                ChargebackResolution.run_id == ChargebackDispute.run_id,
                ChargebackResolution.dispute_id == ChargebackDispute.id,
            ),
        )
        .where(
            ChargebackDispute.run_id == run_id,
            ChargebackDispute.payment_id == payment_id,
            or_(
                ChargebackResolution.outcome.is_(None),
                ChargebackResolution.outcome == ChargebackOutcome.LOST,
            ),
        )
    )
    return session.scalar(statement) is not None


def _lock_running(session: Session, run_id: UUID) -> None:
    status = session.scalar(
        select(BenchmarkRun.status).where(BenchmarkRun.id == run_id).with_for_update()
    )
    if status is not RunStatus.RUNNING:
        raise InvalidChargebackEvidenceError("Dispute action requires a running benchmark")


def _corroborate(session: Session, dispute: ChargebackRead) -> None:
    invoice = InvoiceService(session).get(dispute.run_id, dispute.invoice_id)
    payment = PaymentService(session).get(dispute.run_id, dispute.payment_id)
    if (
        invoice.invoice_type is not InvoiceType.RECEIVABLE
        or invoice.status is not InvoiceStatus.PAID
        or payment.invoice_id != invoice.id
        or payment.payment_type is not PaymentType.INCOMING
        or payment.outcome is not PaymentOutcome.SETTLED
        or payment.amount_cents != dispute.principal_cents
        or invoice.amount_cents != dispute.principal_cents
        or not invoice.invoice_date <= dispute.delivered_on <= dispute.opened_on
    ):
        raise InvalidChargebackEvidenceError(
            "Dispute evidence does not reconcile to the payment and delivery"
        )


def submit_chargeback_evidence(
    session: Session,
    run_id: UUID,
    invoice_id: UUID,
    payment_id: UUID,
    delivery_reference: str,
) -> ChargebackSnapshot:
    _lock_running(session, run_id)
    snapshot = read_chargeback(session, run_id, invoice_id)
    if (
        snapshot is None
        or snapshot.resolution is not None
        or (
            snapshot.dispute.payment_id != payment_id
            or snapshot.dispute.delivery_reference != delivery_reference
        )
    ):
        raise InvalidChargebackEvidenceError("Evidence does not match an open dispute")
    _corroborate(session, snapshot.dispute)
    if snapshot.submitted_on is not None:
        return snapshot
    submitted_on = snapshot.dispute.scenario_date
    session.add(
        ChargebackEvidence(run_id=run_id, dispute_id=snapshot.dispute.id, submitted_on=submitted_on)
    )
    session.flush()
    return snapshot.model_copy(update={"submitted_on": submitted_on})


def chargeback_loss_lines(dispute: ChargebackRead) -> tuple[tuple[str, str, int], ...]:
    return tuple(
        (code, side, amount)
        for code, side, amount in (
            ("5200", "debit", dispute.principal_cents),
            ("5100", "debit", dispute.fee_cents),
            ("1000", "credit", dispute.principal_cents + dispute.fee_cents),
        )
        if amount
    )


def resolve_chargebacks(session: Session, run_id: UUID) -> None:
    """Close all of this run's unresolved disputes at the trusted simulated close date."""
    _lock_running(session, run_id)
    disputes = session.scalars(
        select(ChargebackDispute).where(ChargebackDispute.run_id == run_id)
    ).all()
    for row in disputes:
        with session.begin_nested():
            snapshot = read_chargeback(session, run_id, row.invoice_id)
            if snapshot.resolution is not None:
                continue
            dispute = snapshot.dispute
            _corroborate(session, dispute)
            won = snapshot.submitted_on is not None and dispute.timely(snapshot.submitted_on)
            journal_id = None
            if not won:
                lines = chargeback_loss_lines(dispute)
                accounts = {
                    account.code: account.id
                    for account in LedgerAccountRepository(session).get_by_codes(
                        run_id,
                        [code for code, _, _ in lines],
                    )
                }
                posting = JournalPostingService(session).post(
                    JournalPostingRequest(
                        run_id=run_id,
                        transaction_type=JournalTransactionType.CHARGEBACK,
                        actor_type=ActorType.SYSTEM,
                        description="Simulated dispute principal and conditional fee",
                        lines=tuple(
                            JournalPostingLine(
                                account_id=accounts[code], entry_type=side, amount_cents=amount
                            )
                            for code, side, amount in lines
                        ),
                    )
                )
                journal_id = posting.transaction.id
            session.add(
                ChargebackResolution(
                    run_id=run_id,
                    dispute_id=dispute.id,
                    outcome=ChargebackOutcome.WON if won else ChargebackOutcome.LOST,
                    resolved_on=dispute.closed_on,
                    journal_transaction_id=journal_id,
                )
            )
            session.flush()
