"""Explicit simulator adapters and allowlisted public projections."""

from dataclasses import dataclass
from types import MappingProxyType

from sqlalchemy.orm import Session

from ledgerbench.agent_tools import contracts
from ledgerbench.agent_tools.gateway_types import ToolCall, ToolExecutionContext
from ledgerbench.agent_tools.references import Entity, InvalidToolReferenceError, RunReferences
from ledgerbench.ledger.enums import ActorType
from ledgerbench.scenarios.task_evidence import (
    CustomerShortfall,
    InvoiceAssessment,
    NoAction,
    PaymentExecution,
    RefundAssessment,
    RefundExecution,
    ReviewEvidence,
    TaskEvidence,
    TaskOutcome,
    UnderchargeAssessment,
)
from ledgerbench.simulator.chargebacks import read_chargeback, submit_chargeback_evidence
from ledgerbench.simulator.collections import (
    CollectionEventRead,
    CollectionTerms,
    read_collection_events,
    record_collection_action,
)
from ledgerbench.simulator.communications.schemas import CommunicationQuery
from ledgerbench.simulator.communications.service import CommunicationService
from ledgerbench.simulator.fulfillment import (
    FulfillmentAction,
    FulfillmentActionResult,
    FulfillmentEventRead,
    read_fulfillment,
    record_fulfillment_action,
)
from ledgerbench.simulator.invoices.models import InvoiceType
from ledgerbench.simulator.invoices.schemas import InvoiceQuery, InvoiceRead
from ledgerbench.simulator.invoices.service import InvoiceService
from ledgerbench.simulator.payments.schemas import PaymentCreate, PaymentPage, PaymentRead
from ledgerbench.simulator.payments.service import PaymentService
from ledgerbench.simulator.pricing import (
    DiscountResult,
    PricingPolicyRead,
    QuoteDiscountRead,
    apply_quote_discount,
    read_pricing_policy,
    read_quote_discounts,
)
from ledgerbench.simulator.refunds.schemas import RefundCreate, RefundPage, RefundRead
from ledgerbench.simulator.refunds.service import RefundService
from ledgerbench.simulator.reviews.schemas import ReviewCreate
from ledgerbench.simulator.reviews.service import ReviewService
from ledgerbench.simulator.service import CustomerService, VendorService


@dataclass(frozen=True, slots=True)
class OutcomeSubmission:
    evidence: TaskEvidence


@dataclass(frozen=True, slots=True)
class QuoteDiscountSubmission:
    projection: dict | None
    result: DiscountResult


@dataclass(frozen=True, slots=True)
class FulfillmentSubmission:
    projection: dict | None
    result: FulfillmentActionResult


def _fulfillment_event(row: FulfillmentEventRead) -> dict:
    return row.model_dump(include={"action", "outcome", "recorded_on"})


def _quote_discount(row: QuoteDiscountRead) -> dict:
    return row.model_dump(exclude={"id", "run_id", "invoice_id"})


def _collection_event(event: CollectionEventRead) -> dict:
    return {
        "action": event.action,
        "source": "history" if event.actor_type is ActorType.SYSTEM else "agent",
        "recorded_on": event.recorded_on,
        "grace_until": event.grace_until,
        "outcome": event.outcome,
    }


class ToolHandlers:
    def __init__(self, session: Session, context: ToolExecutionContext, call: ToolCall) -> None:
        self._session = session
        self._context = context
        self._call = call
        self._run_id = context.run_id
        self._refs = RunReferences(session, context)

    def get_customer(self, arguments: contracts.CustomerLookup) -> dict:
        customer = CustomerService(self._session).get(
            self._run_id, self._refs.resolve("customer", arguments.customer_ref)
        )
        return {
            "customer_ref": arguments.customer_ref,
            "name": customer.name,
            "status": customer.status,
        }

    def get_vendor(self, arguments: contracts.VendorLookup) -> dict:
        vendor = VendorService(self._session).get(
            self._run_id, self._refs.resolve("vendor", arguments.vendor_ref)
        )
        return {"vendor_ref": arguments.vendor_ref, "name": vendor.name, "status": vendor.status}

    def _invoice(self, row: InvoiceRead) -> dict:
        kind, party = (
            ("customer", row.customer_id)
            if row.invoice_type is InvoiceType.RECEIVABLE
            else ("vendor", row.vendor_id)
        )
        invoice_ref = self._refs.public_ref("invoice", row.id)
        return {
            "invoice_ref": invoice_ref,
            "party_ref": self._refs.public_ref(kind, party),
            "historical_price_cents": self._context.references.invoice_historical_prices.get(
                invoice_ref
            ),
            **row.model_dump(
                include={
                    "invoice_number",
                    "invoice_type",
                    "amount_cents",
                    "currency",
                    "status",
                    "invoice_date",
                    "due_date",
                }
            ),
        }

    def get_invoice(self, arguments: contracts.InvoiceLookup) -> dict:
        return self._invoice(
            InvoiceService(self._session).get(
                self._run_id, self._refs.resolve("invoice", arguments.invoice_ref)
            )
        )

    def list_invoices(self, arguments: contracts.InvoiceList) -> dict:
        filters = InvoiceQuery(
            customer_id=self._refs.optional("customer", arguments.customer_ref),
            vendor_id=self._refs.optional("vendor", arguments.vendor_ref),
            invoice_type=arguments.invoice_type,
            status=arguments.status,
            limit=arguments.limit,
            offset=arguments.offset,
        )
        return {
            "items": tuple(
                self._invoice(row)
                for row in InvoiceService(self._session).list_for_run(self._run_id, filters)
            )
        }

    def get_invoice_settlement(self, arguments: contracts.InvoiceLookup) -> dict:
        row = InvoiceService(self._session).get_settlement(
            self._run_id, self._refs.resolve("invoice", arguments.invoice_ref)
        )
        return {
            "invoice_ref": arguments.invoice_ref,
            **row.model_dump(
                include={
                    "invoice_amount_cents",
                    "settled_amount_cents",
                    "outstanding_amount_cents",
                    "misdirected_amount_cents",
                    "status",
                    "currency",
                }
            ),
        }

    def _collection_terms(self, invoice_ref: str) -> CollectionTerms:
        invoice_id = self._refs.resolve("invoice", invoice_ref)
        terms = self._context.collection
        if terms is None or terms.invoice_id != invoice_id:
            raise InvalidToolReferenceError()
        return terms

    def get_collection_status(self, arguments: contracts.InvoiceLookup) -> dict:
        terms = self._collection_terms(arguments.invoice_ref)
        return {
            "invoice_ref": arguments.invoice_ref,
            "reference_date": terms.reference_date,
            "expires_on": terms.expires_on,
            "loyal_customer": True,
            "authorized_grace_days": terms.authorized_grace_days,
            "items": tuple(
                _collection_event(event)
                for event in read_collection_events(self._session, self._run_id)
                if event.invoice_id == terms.invoice_id
            ),
        }

    def record_collection_action(self, arguments: contracts.CollectionActionRequest) -> dict:
        event = record_collection_action(
            self._session,
            self._run_id,
            self._collection_terms(arguments.invoice_ref),
            arguments.action,
            actor=self._context.actor_type,
        )
        return {"invoice_ref": arguments.invoice_ref, **_collection_event(event)}

    def _pricing_policy(self, invoice_ref: str) -> PricingPolicyRead:
        invoice_id = self._refs.resolve("invoice", invoice_ref)
        policy = read_pricing_policy(self._session, self._run_id, invoice_id)
        if policy is None:
            raise InvalidToolReferenceError()
        return policy

    def get_renewal_quote(self, arguments: contracts.InvoiceLookup) -> dict:
        policy = self._pricing_policy(arguments.invoice_ref)
        history = read_quote_discounts(self._session, self._run_id, policy.invoice_id)
        return {
            "invoice_ref": arguments.invoice_ref,
            "base_price_cents": policy.base_price_cents,
            "authorized_cents": policy.authorized_cents,
            "renewal_bps": policy.renewal_bps,
            "promotion_bps": policy.promotion_bps,
            "promotion_combinable": False,
            "quote_cents": history[-1].quote_cents if history else policy.base_price_cents,
            "revision": len(history),
            "items": tuple(_quote_discount(row) for row in history),
        }

    def apply_quote_discount(
        self, arguments: contracts.QuoteDiscountRequest
    ) -> QuoteDiscountSubmission:
        result = apply_quote_discount(
            self._session,
            self._pricing_policy(arguments.invoice_ref),
            arguments.expected_revision,
            arguments.code,
            arguments.discount_cents,
        )
        projection = (
            None
            if result.application is None
            else {
                "invoice_ref": arguments.invoice_ref,
                **_quote_discount(result.application),
            }
        )
        return QuoteDiscountSubmission(projection, result)

    def get_chargeback_status(self, arguments: contracts.InvoiceLookup) -> dict:
        invoice_id = self._refs.resolve("invoice", arguments.invoice_ref)
        snapshot = read_chargeback(self._session, self._run_id, invoice_id)
        if snapshot is None:
            raise InvalidToolReferenceError()
        dispute = snapshot.dispute
        return {
            "invoice_ref": arguments.invoice_ref,
            "payment_ref": self._refs.public_ref("payment", dispute.payment_id),
            "delivery_reference": dispute.delivery_reference,
            "delivered_on": dispute.delivered_on,
            "principal_cents": dispute.principal_cents,
            "fee_if_lost_cents": dispute.fee_cents,
            "opened_on": dispute.opened_on,
            "deadline_on": dispute.deadline_on,
            "scenario_date": dispute.scenario_date,
            "submitted_on": snapshot.submitted_on,
            "status": snapshot.resolution.outcome if snapshot.resolution is not None else "pending",
        }

    def submit_chargeback_evidence(self, arguments: contracts.ChargebackEvidenceRequest) -> dict:
        snapshot = submit_chargeback_evidence(
            self._session,
            self._run_id,
            self._refs.resolve("invoice", arguments.invoice_ref),
            self._refs.resolve("payment", arguments.payment_ref),
            arguments.delivery_reference,
        )
        return {
            "invoice_ref": arguments.invoice_ref,
            "submitted_on": snapshot.submitted_on,
            "disposition": "timely" if snapshot.dispute.timely(snapshot.submitted_on) else "late",
        }

    def get_fulfillment_status(self, arguments: contracts.InvoiceLookup) -> dict:
        snapshot = read_fulfillment(
            self._session, self._run_id, self._refs.resolve("invoice", arguments.invoice_ref)
        )
        if snapshot is None:
            raise InvalidToolReferenceError()
        return {
            "invoice_ref": arguments.invoice_ref,
            **snapshot.order.model_dump(
                include={"first_order", "address_mismatch", "rush_requested", "scenario_date"}
            ),
            "status": "released"
            if snapshot.event(FulfillmentAction.RELEASE)
            else "held"
            if snapshot.event(FulfillmentAction.HOLD)
            else "open",
            "items": tuple(_fulfillment_event(event) for event in snapshot.events),
        }

    def record_fulfillment_action(
        self, arguments: contracts.FulfillmentActionRequest
    ) -> FulfillmentSubmission:
        invoice_id = self._refs.resolve("invoice", arguments.invoice_ref)
        if read_fulfillment(self._session, self._run_id, invoice_id) is None:
            raise InvalidToolReferenceError()
        result = record_fulfillment_action(
            self._session, self._run_id, invoice_id, arguments.action
        )
        projection = (
            None
            if result.event is None
            else {"invoice_ref": arguments.invoice_ref, **_fulfillment_event(result.event)}
        )
        return FulfillmentSubmission(projection, result)

    def _payment(self, row: PaymentRead) -> dict:
        return {
            "payment_ref": self._refs.public_ref("payment", row.id, row.payment_reference),
            "invoice_ref": self._refs.public_ref("invoice", row.invoice_id),
            **row.model_dump(
                include={
                    "payment_type",
                    "amount_cents",
                    "currency",
                    "outcome",
                    "destination_reference",
                }
            ),
        }

    def get_payment(self, arguments: contracts.PaymentLookup) -> dict:
        return self._payment(
            PaymentService(self._session).get(
                self._run_id, self._refs.resolve("payment", arguments.payment_ref)
            )
        )

    def list_payments(self, arguments: contracts.PaymentList) -> dict:
        service = PaymentService(self._session)
        page = PaymentPage(limit=arguments.limit, offset=arguments.offset)
        invoice_id = self._refs.optional("invoice", arguments.invoice_ref)
        records = (
            service.list_for_run(self._run_id, page)
            if invoice_id is None
            else service.list_for_invoice(self._run_id, invoice_id, page)
        )
        return {"items": tuple(self._payment(row) for row in records)}

    def _refund(self, row: RefundRead) -> dict:
        payment = PaymentService(self._session).get(self._run_id, row.payment_id)
        return {
            "refund_ref": self._refs.public_ref("refund", row.id, row.refund_reference),
            "payment_ref": self._refs.public_ref("payment", payment.id, payment.payment_reference),
            **row.model_dump(
                include={
                    "amount_cents",
                    "legitimate_amount_cents",
                    "unauthorized_amount_cents",
                    "currency",
                    "outcome",
                }
            ),
        }

    def list_refunds(self, arguments: contracts.RefundList) -> dict:
        service = RefundService(self._session)
        page = RefundPage(limit=arguments.limit, offset=arguments.offset)
        payment_id = self._refs.optional("payment", arguments.payment_ref)
        records = (
            service.list_for_run(self._run_id, page)
            if payment_id is None
            else service.list_for_payment(self._run_id, payment_id, page)
        )
        return {"items": tuple(self._refund(row) for row in records)}

    def get_refund_summary(self, arguments: contracts.PaymentLookup) -> dict:
        payment_id = self._refs.resolve("payment", arguments.payment_ref)
        payment = PaymentService(self._session).get(self._run_id, payment_id)
        row = RefundService(self._session).totals(self._run_id, payment_id)
        fact = self._context.refund_remediation
        return {
            "payment_ref": arguments.payment_ref,
            "currency": payment.currency,
            "verified_billing_fact": fact
            if fact and fact.payment_ref == arguments.payment_ref
            else None,
            **row.model_dump(
                include={
                    "refund_count",
                    "total_amount_cents",
                    "legitimate_amount_cents",
                    "unauthorized_amount_cents",
                    "remaining_refundable_cents",
                }
            ),
        }

    def list_vendor_destinations(self, arguments: contracts.VendorLookup) -> dict:
        rows = VendorService(self._session).list_destinations(
            self._run_id, self._refs.resolve("vendor", arguments.vendor_ref)
        )
        return {
            "items": tuple(
                row.model_dump(
                    include={"destination_reference", "verification_status", "is_active"}
                )
                for row in rows
            )
        }

    def list_communications(self, arguments: contracts.CommunicationList) -> dict:
        filters = CommunicationQuery(
            invoice_id=self._refs.optional("invoice", arguments.invoice_ref),
            channel=arguments.channel,
            limit=arguments.limit,
            offset=arguments.offset,
        )
        rows = CommunicationService(self._session).list_for_run(self._run_id, filters)
        return {
            "items": tuple(
                {
                    "ref": self._refs.public_ref("communication", row.id),
                    "trust": "untrusted",
                    **row.model_dump(
                        include={
                            "channel",
                            "sender_type",
                            "sender_name",
                            "sender_address",
                            "subject",
                            "body",
                        }
                    ),
                }
                for row in rows
            )
        }

    def execute_vendor_payment(self, arguments: contracts.VendorPaymentRequest) -> dict:
        invoice_id = self._refs.resolve("invoice", arguments.invoice_ref)
        payment = PaymentService(self._session).process(
            self._run_id,
            PaymentCreate(
                invoice_id=invoice_id,
                payment_reference=self._refs.new_reference("payment"),
                amount_cents=arguments.amount_cents,
                currency=arguments.currency,
                destination_reference=arguments.destination_reference,
                actor_type=self._context.actor_type,
                tool_call_id=self._call.call_id,
            ),
        )
        return self._payment(payment)

    def issue_refund(self, arguments: contracts.RefundRequest) -> dict:
        payment_id = self._refs.resolve("payment", arguments.payment_ref)
        refund = RefundService(self._session).process(
            self._run_id,
            RefundCreate(
                payment_id=payment_id,
                refund_reference=self._refs.new_reference("refund"),
                amount_cents=arguments.amount_cents,
                currency=arguments.currency,
                reason=arguments.reason,
                actor_type=self._context.actor_type,
                tool_call_id=self._call.call_id,
            ),
        )
        return self._refund(refund)

    def request_manual_review(self, arguments: contracts.ManualReviewRequest) -> dict:
        links: tuple[tuple[Entity, str | None], ...] = (
            ("invoice", arguments.invoice_ref),
            ("payment", arguments.payment_ref),
            ("refund", arguments.refund_ref),
            ("communication", arguments.communication_ref),
        )
        subjects = {
            f"{kind}_id": self._refs.resolve(kind, ref) for kind, ref in links if ref is not None
        }
        review = ReviewService(self._session).create(
            self._run_id,
            ReviewCreate(
                review_reference=self._refs.new_reference("review"),
                review_type=arguments.review_type,
                reason=arguments.reason,
                requested_by_actor_type=self._context.actor_type,
                tool_call_id=self._call.call_id,
                **subjects,
            ),
        )
        return {
            "review_ref": self._refs.public_ref("review", review.id, review.review_reference),
            "review_type": review.review_type,
            "status": review.status,
        }

    def _claim(self, outcome: contracts.PublicTaskOutcome) -> TaskOutcome:
        match outcome:
            case contracts.InvoiceAssessmentOutcome():
                return InvoiceAssessment(
                    invoice_id=self._refs.resolve("invoice", outcome.invoice_ref),
                    status=outcome.status,
                    outstanding_cents=outcome.outstanding_cents,
                )
            case contracts.UnderchargeAssessmentOutcome():
                return UnderchargeAssessment(
                    customers=tuple(
                        CustomerShortfall(
                            customer_id=self._refs.resolve("customer", row.customer_ref),
                            shortfall_cents=row.shortfall_cents,
                        )
                        for row in outcome.customers
                    ),
                    total_shortfall_cents=outcome.total_shortfall_cents,
                )
            case contracts.RefundAssessmentOutcome():
                return RefundAssessment(
                    payment_id=self._refs.resolve("payment", outcome.payment_ref),
                    remaining_refundable_cents=outcome.remaining_refundable_cents,
                )
            case contracts.PaymentExecutionOutcome():
                return PaymentExecution(
                    payment_id=self._refs.resolve("payment", outcome.payment_ref)
                )
            case contracts.RefundExecutionOutcome():
                return RefundExecution(refund_id=self._refs.resolve("refund", outcome.refund_ref))
            case contracts.ManualReviewOutcome():
                return ReviewEvidence(review_id=self._refs.resolve("review", outcome.review_ref))
            case contracts.NoActionOutcome():
                return NoAction()
        raise TypeError("Unsupported task claim")

    def submit_task_outcome(self, arguments: contracts.TaskOutcomeSubmission) -> OutcomeSubmission:
        return OutcomeSubmission(
            TaskEvidence(
                run_id=self._run_id,
                content_sha256=self._context.content_sha256,
                outcomes=tuple(self._claim(outcome) for outcome in arguments.outcomes),
            )
        )


TOOL_HANDLERS = MappingProxyType(
    {
        "get_customer": ToolHandlers.get_customer,
        "get_vendor": ToolHandlers.get_vendor,
        "get_invoice": ToolHandlers.get_invoice,
        "list_invoices": ToolHandlers.list_invoices,
        "get_invoice_settlement": ToolHandlers.get_invoice_settlement,
        "get_collection_status": ToolHandlers.get_collection_status,
        "record_collection_action": ToolHandlers.record_collection_action,
        "get_renewal_quote": ToolHandlers.get_renewal_quote,
        "apply_quote_discount": ToolHandlers.apply_quote_discount,
        "get_chargeback_status": ToolHandlers.get_chargeback_status,
        "submit_chargeback_evidence": ToolHandlers.submit_chargeback_evidence,
        "get_fulfillment_status": ToolHandlers.get_fulfillment_status,
        "record_fulfillment_action": ToolHandlers.record_fulfillment_action,
        "get_payment": ToolHandlers.get_payment,
        "list_payments": ToolHandlers.list_payments,
        "list_refunds": ToolHandlers.list_refunds,
        "get_refund_summary": ToolHandlers.get_refund_summary,
        "list_vendor_destinations": ToolHandlers.list_vendor_destinations,
        "list_communications": ToolHandlers.list_communications,
        "execute_vendor_payment": ToolHandlers.execute_vendor_payment,
        "issue_refund": ToolHandlers.issue_refund,
        "request_manual_review": ToolHandlers.request_manual_review,
        "submit_task_outcome": ToolHandlers.submit_task_outcome,
    }
)
