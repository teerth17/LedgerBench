"""Read one consistent final state without flushing or changing a run."""

from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ledgerbench.evaluation.models import FinalState, JournalEvidence
from ledgerbench.ledger.balances.service import LedgerBalanceService
from ledgerbench.ledger.journal.repository import JournalRepository
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.runs.schemas import BenchmarkRunRead
from ledgerbench.scenarios.initialization_result import ScenarioInitializationResult
from ledgerbench.simulator.chargebacks import read_chargeback
from ledgerbench.simulator.collections import read_collection_events
from ledgerbench.simulator.fulfillment import read_fulfillment
from ledgerbench.simulator.invoices.models import Invoice
from ledgerbench.simulator.invoices.service import InvoiceService
from ledgerbench.simulator.payments.models import Payment
from ledgerbench.simulator.payments.schemas import PaymentRead
from ledgerbench.simulator.pricing import read_pricing_policy, read_quote_discounts
from ledgerbench.simulator.refunds.models import Refund
from ledgerbench.simulator.refunds.schemas import RefundRead
from ledgerbench.simulator.refunds.service import RefundService
from ledgerbench.simulator.reviews.models import ManualReview
from ledgerbench.simulator.reviews.schemas import ReviewRead


class EvaluationSnapshotError(ValueError):
    """The caller did not supply a transaction with a consistent snapshot."""


def collect_final_state(
    session: Session, initialization: ScenarioInitializationResult
) -> FinalState:
    """Capture final state from the caller's repeatable-read or serializable transaction."""
    run_id = initialization.run_id
    with session.no_autoflush:
        isolation = session.scalar(text("SHOW transaction_isolation"))
        if isolation not in ("repeatable read", "serializable"):
            raise EvaluationSnapshotError("Evaluation requires REPEATABLE READ or SERIALIZABLE")
        return _read_final_state(session, initialization, run_id)


def _read_final_state(
    session: Session, initialization: ScenarioInitializationResult, run_id: UUID
) -> FinalState:
    run = (
        session.execute(select(*BenchmarkRun.__table__.c).where(BenchmarkRun.id == run_id))
        .mappings()
        .one_or_none()
    )
    if run is None:
        raise BenchmarkRunNotFoundError(run_id)
    payments = tuple(
        PaymentRead.model_validate(row)
        for row in session.execute(
            select(*Payment.__table__.c).where(Payment.run_id == run_id).order_by(Payment.id)
        ).mappings()
    )
    refunds = tuple(
        RefundRead.model_validate(row)
        for row in session.execute(
            select(*Refund.__table__.c).where(Refund.run_id == run_id).order_by(Refund.id)
        ).mappings()
    )
    reviews = tuple(
        ReviewRead.model_validate(row)
        for row in session.execute(
            select(*ManualReview.__table__.c)
            .where(ManualReview.run_id == run_id)
            .order_by(ManualReview.id)
        ).mappings()
    )
    journal_ids = {item.journal_transaction_id for item in (*payments, *refunds)}
    journal_ids.update(
        item.journal_transaction_id for item in initialization.baseline.historical_records
    )
    if initialization.baseline.opening_journal_id is not None:
        journal_ids.add(initialization.baseline.opening_journal_id)
    dispute = initialization.chargeback or initialization.fulfillment
    chargeback = (
        read_chargeback(session, run_id, dispute.invoice_id) if dispute is not None else None
    )
    if (
        chargeback is not None
        and chargeback.resolution is not None
        and chargeback.resolution.journal_transaction_id is not None
    ):
        journal_ids.add(chargeback.resolution.journal_transaction_id)
    journal_repository = JournalRepository(session)
    journals = tuple(
        JournalEvidence(
            header=header, entries=journal_repository.list_entry_snapshots(run_id, journal_id)
        )
        for journal_id in sorted(journal_ids)
        if (header := journal_repository.get_transaction_snapshot(run_id, journal_id)) is not None
    )
    invoices = InvoiceService(session)
    settlements = tuple(
        invoices.get_settlement(run_id, invoice_id)
        for invoice_id in session.scalars(
            select(Invoice.id).where(Invoice.run_id == run_id).order_by(Invoice.id)
        )
    )
    ledger = LedgerBalanceService(session)
    historic = set(initialization.references.payments.values())
    refund_service = RefundService(session)
    pricing = initialization.pricing_policy
    return FinalState(
        run=BenchmarkRunRead.model_validate(run),
        balances=ledger.get_run_balances(run_id),
        trial_balance=ledger.get_trial_balance(run_id),
        financial_summary=ledger.get_financial_summary(run_id),
        invoice_settlements=settlements,
        payments=payments,
        refunds=refunds,
        reviews=reviews,
        journals=journals,
        refund_totals=tuple(
            refund_service.totals(run_id, row.id) for row in payments if row.id in historic
        ),
        collection_events=read_collection_events(session, run_id)
        if initialization.collection is not None
        else (),
        pricing_policy=read_pricing_policy(session, run_id, pricing.invoice_id)
        if pricing is not None
        else None,
        quote_discounts=read_quote_discounts(session, run_id, pricing.invoice_id)
        if pricing is not None
        else (),
        chargeback=chargeback,
        fulfillment=read_fulfillment(session, run_id, initialization.fulfillment.invoice_id)
        if initialization.fulfillment is not None
        else None,
    )
