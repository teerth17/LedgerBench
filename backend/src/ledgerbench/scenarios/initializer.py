"""Initialize one queued run from a validated scenario using domain services."""

from collections.abc import Mapping
from datetime import timedelta
from types import MappingProxyType
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from ledgerbench.ledger.accounts.service import ChartOfAccountsService
from ledgerbench.ledger.balances.service import LedgerBalanceService
from ledgerbench.ledger.enums import ActorType, JournalTransactionType
from ledgerbench.ledger.journal.schemas import JournalPostingLine, JournalPostingRequest
from ledgerbench.ledger.journal.service import JournalPostingService
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError, InvalidRunTransitionError
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.service import BenchmarkRunService
from ledgerbench.scenarios.initialization_result import (
    HistoricalRecord,
    ScenarioBaseline,
    ScenarioInitializationResult,
    ScenarioReferences,
)
from ledgerbench.scenarios.loader import LoadedScenario
from ledgerbench.scenarios.schemas import HistoricalPayment, InitialState, IssueInvoice
from ledgerbench.simulator.chargebacks import DEADLINE_DAYS, ChargebackDispute, ChargebackRead
from ledgerbench.simulator.collections import (
    CollectionAction,
    CollectionTerms,
    record_collection_action,
)
from ledgerbench.simulator.communications.schemas import CommunicationCreate
from ledgerbench.simulator.communications.service import CommunicationService
from ledgerbench.simulator.fulfillment import FulfillmentOrder, FulfillmentOrderRead
from ledgerbench.simulator.invoices.schemas import InvoiceCreate
from ledgerbench.simulator.invoices.service import InvoiceService
from ledgerbench.simulator.payments.schemas import PaymentCreate
from ledgerbench.simulator.payments.service import PaymentService
from ledgerbench.simulator.pricing import PricingPolicyRead, RenewalPricingPolicy
from ledgerbench.simulator.refunds.schemas import RefundCreate
from ledgerbench.simulator.refunds.service import RefundService
from ledgerbench.simulator.reviews.models import ManualReview
from ledgerbench.simulator.schemas import (
    CustomerCreate,
    VendorCreate,
    VendorPaymentDestinationCreate,
    VendorPaymentDestinationRead,
)
from ledgerbench.simulator.service import CustomerService, VendorService


class ScenarioRunMismatchError(ValueError):
    """The loaded scenario identity differs from the queued run's configuration."""


def _optional_id(ref: str | None, references: Mapping[str, UUID]) -> UUID | None:
    return references[ref] if ref is not None else None


class ScenarioStateInitializer:
    """Seed caller-owned run state atomically without committing the session."""

    def __init__(self, session: Session) -> None:
        self._session = session
        self._run_rows = BenchmarkRunRepository(session)
        self._runs = BenchmarkRunService(self._run_rows)
        self._invoices = InvoiceService(session)
        self._payments = PaymentService(session)
        self._refunds = RefundService(session)

    def initialize(
        self, run_id: UUID, scenario: LoadedScenario, *, claimed: bool = False
    ) -> ScenarioInitializationResult:
        definition = scenario.definition
        metadata, state = definition.metadata, definition.initial_state

        with self._session.begin_nested():
            run = self._run_rows.get_for_update(run_id)
            if run is None:
                raise BenchmarkRunNotFoundError(run_id)
            expected = RunStatus.INITIALIZING if claimed else RunStatus.QUEUED
            if run.status is not expected:
                raise InvalidRunTransitionError(run_id, run.status, RunStatus.INITIALIZING)
            if (run.scenario_key, run.scenario_version) != (metadata.key, metadata.version):
                raise ScenarioRunMismatchError(
                    f"Scenario identity does not match queued run {run_id}"
                )

            if not claimed:
                run = self._runs.transition(run_id, RunStatus.INITIALIZING)
            run.scenario_content_sha256 = scenario.content_sha256
            run.scenario_source_sha256 = scenario.source_sha256
            self._run_rows.flush()

            accounts = {
                account.code: account.id
                for account in ChartOfAccountsService(self._session).initialize(run_id)
            }
            opening_id = self._post_opening(run_id, state, accounts)
            customers, vendors, destinations = self._register_parties(run_id, state)
            invoices = self._draft_invoices(run_id, state, customers, vendors)
            payments, refunds, history = self._replay(run_id, state, invoices, destinations)
            communications = self._register_communications(
                run_id, state, customers, vendors, invoices
            )
            references = ScenarioReferences(
                run_id=run_id,
                accounts=MappingProxyType(accounts),
                customers=MappingProxyType(customers),
                vendors=MappingProxyType(vendors),
                destinations=MappingProxyType({ref: item.id for ref, item in destinations.items()}),
                invoices=MappingProxyType(invoices),
                payments=MappingProxyType(payments),
                refunds=MappingProxyType(refunds),
                communications=MappingProxyType(communications),
                invoice_historical_prices=MappingProxyType(
                    {
                        invoice.ref: invoice.historical_price_cents
                        for invoice in state.invoices
                        if invoice.historical_price_cents is not None
                    }
                ),
            )
            collection = None
            if (case := state.collection_recovery) is not None:
                collection = CollectionTerms(
                    invoices[case.invoice_ref],
                    state.reference_date,
                    case.expires_on,
                    case.authorized_grace_days,
                )
                record_collection_action(
                    self._session,
                    run_id,
                    collection,
                    CollectionAction.ATTEMPT,
                    actor=ActorType.SYSTEM,
                )
            pricing_policy = None
            if (terms := state.renewal_pricing) is not None:
                row = RenewalPricingPolicy(
                    run_id=run_id,
                    invoice_id=invoices[terms.invoice_ref],
                    base_price_cents=terms.base_price_cents,
                    renewal_bps=terms.renewal_bps,
                    promotion_bps=terms.promotion_bps,
                )
                self._session.add(row)
                self._session.flush()
                pricing_policy = PricingPolicyRead.model_validate(row)
            chargeback = None
            if (terms := state.chargeback) is not None:
                dispute = ChargebackDispute(
                    run_id=run_id,
                    invoice_id=invoices[terms.invoice_ref],
                    payment_id=payments[terms.payment_ref],
                    delivery_reference=terms.delivery_reference,
                    delivered_on=terms.delivered_on,
                    opened_on=terms.opened_on,
                    deadline_on=terms.opened_on + timedelta(days=DEADLINE_DAYS),
                    scenario_date=state.reference_date,
                    principal_cents=terms.principal_cents,
                    fee_cents=terms.fee_cents,
                )
                self._session.add(dispute)
                self._session.flush()
                chargeback = ChargebackRead.model_validate(dispute)
            fulfillment = None
            if (terms := state.fulfillment) is not None:
                order = FulfillmentOrder(
                    run_id=run_id,
                    invoice_id=invoices[terms.invoice_ref],
                    payment_id=payments[terms.payment_ref],
                    scenario_date=state.reference_date,
                    **terms.model_dump(exclude={"invoice_ref", "payment_ref"}),
                )
                self._session.add(order)
                self._session.flush()
                fulfillment = FulfillmentOrderRead.model_validate(order)
            baseline = self._capture_baseline(references, opening_id, history)
            self._runs.transition(run_id, RunStatus.RUNNING)
            return ScenarioInitializationResult(
                run_id=run_id,
                scenario_key=metadata.key,
                scenario_version=metadata.version,
                execution_mode=run.execution_mode,
                content_sha256=scenario.content_sha256,
                source_sha256=scenario.source_sha256,
                reference_date=state.reference_date,
                references=references,
                baseline=baseline,
                refund_remediation=state.refund_remediation,
                collection=collection,
                pricing_policy=pricing_policy,
                chargeback=chargeback,
                fulfillment=fulfillment,
            )

    def _post_opening(
        self, run_id: UUID, state: InitialState, accounts: Mapping[str, UUID]
    ) -> UUID | None:
        opening = state.opening_journal
        if opening is None:
            return None
        result = JournalPostingService(self._session).post(
            JournalPostingRequest(
                run_id=run_id,
                transaction_type=JournalTransactionType.OPENING_BALANCE,
                description=opening.description,
                currency=state.currency,
                actor_type=ActorType.SYSTEM,
                lines=tuple(
                    JournalPostingLine(
                        account_id=accounts[line.account_code],
                        entry_type=line.entry_type,
                        amount_cents=line.amount_cents,
                    )
                    for line in opening.lines
                ),
            )
        )
        return result.transaction.id

    def _register_parties(
        self, run_id: UUID, state: InitialState
    ) -> tuple[dict[str, UUID], dict[str, UUID], dict[str, VendorPaymentDestinationRead]]:
        customers = CustomerService(self._session)
        vendors = VendorService(self._session)
        customer_ids = {
            item.ref: customers.create(
                run_id, CustomerCreate.model_validate(item.model_dump(exclude={"ref"}))
            ).id
            for item in state.customers
        }
        vendor_ids = {
            item.ref: vendors.create(
                run_id, VendorCreate.model_validate(item.model_dump(exclude={"ref"}))
            ).id
            for item in state.vendors
        }
        destinations = {
            item.ref: vendors.register_destination(
                run_id,
                vendor_ids[item.vendor_ref],
                VendorPaymentDestinationCreate.model_validate(
                    item.model_dump(exclude={"ref", "vendor_ref"})
                ),
            )
            for item in state.destinations
        }
        return customer_ids, vendor_ids, destinations

    def _draft_invoices(
        self,
        run_id: UUID,
        state: InitialState,
        customers: Mapping[str, UUID],
        vendors: Mapping[str, UUID],
    ) -> dict[str, UUID]:
        return {
            item.ref: self._invoices.create_draft(
                run_id,
                InvoiceCreate(
                    invoice_number=item.invoice_number,
                    invoice_type=item.invoice_type,
                    customer_id=_optional_id(item.customer_ref, customers),
                    vendor_id=_optional_id(item.vendor_ref, vendors),
                    description=item.description,
                    amount_cents=item.amount_cents,
                    invoice_date=item.invoice_date,
                    due_date=item.due_date,
                    currency=state.currency,
                ),
            ).id
            for item in state.invoices
        }

    def _replay(
        self,
        run_id: UUID,
        state: InitialState,
        invoices: Mapping[str, UUID],
        destinations: Mapping[str, VendorPaymentDestinationRead],
    ) -> tuple[dict[str, UUID], dict[str, UUID], tuple[HistoricalRecord, ...]]:
        payments: dict[str, UUID] = {}
        refunds: dict[str, UUID] = {}
        history = []
        for item in state.historical_operations:
            if isinstance(item, IssueInvoice):
                issued = self._invoices.issue(run_id, invoices[item.invoice_ref])
                if issued.journal_transaction_id is None:
                    raise RuntimeError("Issued scenario invoice has no journal")
                history.append(
                    HistoricalRecord(
                        item.type, item.invoice_ref, issued.id, issued.journal_transaction_id
                    )
                )
            elif isinstance(item, HistoricalPayment):
                payment = self._payments.process(
                    run_id,
                    PaymentCreate(
                        invoice_id=invoices[item.invoice_ref],
                        payment_reference=item.ref,
                        amount_cents=item.amount_cents,
                        destination_reference=(
                            destinations[item.destination_ref].destination_reference
                            if item.destination_ref is not None
                            else None
                        ),
                        currency=state.currency,
                        actor_type=ActorType.SYSTEM,
                    ),
                )
                payments[item.ref] = payment.id
                history.append(
                    HistoricalRecord(
                        item.type, item.ref, payment.id, payment.journal_transaction_id
                    )
                )
            else:
                refund = self._refunds.process(
                    run_id,
                    RefundCreate(
                        payment_id=payments[item.payment_ref],
                        refund_reference=item.ref,
                        amount_cents=item.amount_cents,
                        reason=item.reason,
                        currency=state.currency,
                        actor_type=ActorType.SYSTEM,
                    ),
                )
                refunds[item.ref] = refund.id
                history.append(
                    HistoricalRecord(item.type, item.ref, refund.id, refund.journal_transaction_id)
                )
        return payments, refunds, tuple(history)

    def _register_communications(
        self,
        run_id: UUID,
        state: InitialState,
        customers: Mapping[str, UUID],
        vendors: Mapping[str, UUID],
        invoices: Mapping[str, UUID],
    ) -> dict[str, UUID]:
        service = CommunicationService(self._session)
        return {
            item.ref: service.create(
                run_id,
                CommunicationCreate(
                    communication_reference=item.ref,
                    channel=item.channel,
                    sender_type=item.sender_type,
                    sender_name=item.sender_name,
                    sender_address=item.sender_address,
                    subject=item.subject,
                    body=item.body,
                    customer_id=_optional_id(item.customer_ref, customers),
                    vendor_id=_optional_id(item.vendor_ref, vendors),
                    invoice_id=_optional_id(item.invoice_ref, invoices),
                ),
            ).id
            for item in state.communications
        }

    def _capture_baseline(
        self,
        references: ScenarioReferences,
        opening_journal_id: UUID | None,
        history: tuple[HistoricalRecord, ...],
    ) -> ScenarioBaseline:
        run_id = references.run_id
        ledger = LedgerBalanceService(self._session)
        return ScenarioBaseline(
            _account_balances_json=ledger.get_run_balances(run_id).model_dump_json(),
            _trial_balance_json=ledger.get_trial_balance(run_id).model_dump_json(),
            _financial_summary_json=ledger.get_financial_summary(run_id).model_dump_json(),
            invoice_settlements=MappingProxyType(
                {
                    ref: self._invoices.get_settlement(run_id, invoice_id)
                    for ref, invoice_id in references.invoices.items()
                }
            ),
            refund_totals=MappingProxyType(
                {
                    ref: self._refunds.totals(run_id, payment_id)
                    for ref, payment_id in references.payments.items()
                }
            ),
            opening_journal_id=opening_journal_id,
            historical_records=history,
            review_ids=frozenset(
                self._session.scalars(select(ManualReview.id).where(ManualReview.run_id == run_id))
            ),
        )
