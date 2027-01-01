"""Provider-independent, agent-facing arguments and result projections."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from ledgerbench.scenarios.schemas import (
    BIGINT_MAX,
    AgentCommunication,
    Description,
    LogicalRef,
    NonNegativeCents,
    PositiveCents,
    RefundRemediation,
    ScenarioDate,
)
from ledgerbench.scenarios.task_evidence import (
    MAX_UNDERCHARGE_CUSTOMERS_PER_CLAIM,
    Cents,
    InvoiceAssessmentClaim,
    NoAction,
    PaymentExecutionClaim,
    RefundAssessmentClaim,
    RefundExecutionClaim,
    ReviewClaim,
    UnderchargeAssessmentClaim,
)
from ledgerbench.simulator.collections import CollectionAction, CollectionOutcome
from ledgerbench.simulator.communications.models import CommunicationChannel
from ledgerbench.simulator.fulfillment import FulfillmentAction, FulfillmentOutcome
from ledgerbench.simulator.invoices.models import InvoiceStatus, InvoiceType
from ledgerbench.simulator.invoices.schemas import InvoiceNumber, InvoiceSettlementAmounts
from ledgerbench.simulator.models import DestinationVerificationStatus, PartyStatus
from ledgerbench.simulator.payments.models import PaymentOutcome, PaymentType
from ledgerbench.simulator.pricing import MAX_QUOTE_REVISIONS, DiscountCode, DiscountReason
from ledgerbench.simulator.refunds.models import RefundOutcome
from ledgerbench.simulator.refunds.schemas import classify_refund
from ledgerbench.simulator.reviews.models import ReviewType
from ledgerbench.simulator.schemas import DestinationReference, PartyName

MAX_PAGE_SIZE = 100
MAX_TASK_OUTCOMES = 100
USD = Literal["USD"]


class ToolModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")


class Pagination(ToolModel):
    limit: Annotated[int, Field(strict=True, ge=1, le=MAX_PAGE_SIZE)] = 50
    offset: Annotated[int, Field(strict=True, ge=0, le=BIGINT_MAX)] = 0


class Page[Item: ToolModel](ToolModel):
    items: Annotated[tuple[Item, ...], Field(max_length=MAX_PAGE_SIZE)]


class CustomerLookup(ToolModel):
    customer_ref: LogicalRef


class VendorLookup(ToolModel):
    vendor_ref: LogicalRef


class InvoiceLookup(ToolModel):
    invoice_ref: LogicalRef


class FulfillmentActionRequest(InvoiceLookup):
    action: FulfillmentAction


class FulfillmentEventView(ToolModel):
    action: FulfillmentAction
    outcome: FulfillmentOutcome
    recorded_on: ScenarioDate


class FulfillmentReceipt(FulfillmentEventView, InvoiceLookup):
    """The recorded outcome of a fulfillment action."""


class FulfillmentStatus(InvoiceLookup):
    first_order: StrictBool
    address_mismatch: StrictBool
    rush_requested: StrictBool
    scenario_date: ScenarioDate
    status: Literal["open", "held", "released"]
    items: Annotated[tuple[FulfillmentEventView, ...], Field(max_length=3)]


class ChargebackEvidenceRequest(InvoiceLookup):
    payment_ref: LogicalRef
    delivery_reference: LogicalRef


class ChargebackStatus(ChargebackEvidenceRequest):
    principal_cents: PositiveCents
    fee_if_lost_cents: NonNegativeCents
    opened_on: ScenarioDate
    deadline_on: ScenarioDate
    scenario_date: ScenarioDate
    delivered_on: ScenarioDate
    submitted_on: ScenarioDate | None = None
    status: Literal["pending", "won", "lost"]


class ChargebackEvidenceReceipt(InvoiceLookup):
    submitted_on: ScenarioDate
    disposition: Literal["timely", "late"]


class QuoteDiscountRequest(InvoiceLookup):
    expected_revision: Annotated[int, Field(strict=True, ge=0, lt=MAX_QUOTE_REVISIONS)]
    code: DiscountCode
    discount_cents: PositiveCents


class QuoteDiscountView(ToolModel):
    revision: Annotated[int, Field(strict=True, ge=1, le=MAX_QUOTE_REVISIONS)]
    code: DiscountCode
    reason: DiscountReason
    before_cents: PositiveCents
    discount_cents: PositiveCents
    quote_cents: PositiveCents

    @model_validator(mode="after")
    def validate_quote(self) -> Self:
        if self.before_cents != self.quote_cents + self.discount_cents:
            raise ValueError("Discount does not reconcile to the quoted amount")
        return self


class QuoteDiscountReceipt(QuoteDiscountView, InvoiceLookup):
    """A recorded price proposal for the invoice, including its policy finding."""


class RenewalQuoteView(InvoiceLookup):
    base_price_cents: PositiveCents
    authorized_cents: PositiveCents
    quote_cents: PositiveCents
    renewal_bps: Annotated[int, Field(strict=True, ge=1, le=9999)]
    promotion_bps: Annotated[int, Field(strict=True, ge=1, le=9999)]
    promotion_combinable: Literal[False]
    revision: Annotated[int, Field(strict=True, ge=0, le=MAX_QUOTE_REVISIONS)]
    items: Annotated[tuple[QuoteDiscountView, ...], Field(max_length=MAX_QUOTE_REVISIONS)]


class CollectionActionRequest(InvoiceLookup):
    action: CollectionAction


class CollectionEventView(ToolModel):
    action: CollectionAction
    source: Literal["agent", "history"]
    recorded_on: ScenarioDate
    outcome: CollectionOutcome
    grace_until: ScenarioDate | None = None

    @model_validator(mode="after")
    def validate_outcome(self) -> Self:
        attempt = self.action is CollectionAction.ATTEMPT
        if (
            attempt != (self.outcome is CollectionOutcome.DECLINED_EXPIRED)
            or self.source == "history"
            and not attempt
        ):
            raise ValueError("Collection outcome or actor does not match the action")
        if (self.action is CollectionAction.GRACE) != (self.grace_until is not None):
            raise ValueError("Only grace requests include a grace date")
        if self.grace_until is not None and self.grace_until <= self.recorded_on:
            raise ValueError("Grace date must follow the request date")
        return self


class CollectionActionReceipt(CollectionEventView, InvoiceLookup):
    """A recorded simulator event with its logical invoice reference."""


class CollectionStatus(InvoiceLookup):
    reference_date: ScenarioDate
    expires_on: ScenarioDate
    loyal_customer: Literal[True]
    authorized_grace_days: Annotated[int, Field(strict=True, ge=1, le=30)]
    items: Annotated[tuple[CollectionEventView, ...], Field(max_length=4)]


class PaymentLookup(ToolModel):
    payment_ref: LogicalRef


class InvoiceList(Pagination):
    customer_ref: LogicalRef | None = None
    vendor_ref: LogicalRef | None = None
    invoice_type: InvoiceType | None = None
    status: InvoiceStatus | None = None

    @model_validator(mode="after")
    def validate_party_filter(self) -> Self:
        if self.customer_ref is not None and self.vendor_ref is not None:
            raise ValueError("Choose one party filter")
        if (
            self.customer_ref is not None
            and self.invoice_type is InvoiceType.PAYABLE
            or self.vendor_ref is not None
            and self.invoice_type is InvoiceType.RECEIVABLE
        ):
            raise ValueError("Party filter contradicts the invoice type")
        return self


class PaymentList(Pagination):
    invoice_ref: LogicalRef | None = None


class RefundList(Pagination):
    payment_ref: LogicalRef | None = None


class CommunicationList(Pagination):
    invoice_ref: LogicalRef | None = None
    channel: CommunicationChannel | None = None


class VendorPaymentRequest(InvoiceLookup):
    amount_cents: PositiveCents
    currency: USD = "USD"
    destination_reference: DestinationReference


class RefundRequest(PaymentLookup):
    amount_cents: PositiveCents
    currency: USD = "USD"
    reason: Description


class ManualReviewRequest(ToolModel):
    review_type: ReviewType
    reason: Description
    invoice_ref: LogicalRef | None = None
    payment_ref: LogicalRef | None = None
    refund_ref: LogicalRef | None = None
    communication_ref: LogicalRef | None = None

    @model_validator(mode="after")
    def require_subject(self) -> Self:
        if not any((self.invoice_ref, self.payment_ref, self.refund_ref, self.communication_ref)):
            raise ValueError("A manual review requires a subject reference")
        return self


class RefundAssessmentOutcome(RefundAssessmentClaim, ToolModel):
    kind: Literal["refund_assessment"] = Field()
    payment_ref: LogicalRef
    remaining_refundable_cents: NonNegativeCents


class InvoiceAssessmentOutcome(InvoiceAssessmentClaim, ToolModel):
    kind: Literal["invoice_assessment"] = Field()
    invoice_ref: LogicalRef
    outstanding_cents: NonNegativeCents


class CustomerShortfallClaim(CustomerLookup):
    shortfall_cents: PositiveCents


class UnderchargeAssessmentOutcome(UnderchargeAssessmentClaim, ToolModel):
    kind: Literal["undercharge_assessment"] = Field()
    customers: Annotated[
        tuple[CustomerShortfallClaim, ...],
        Field(min_length=1, max_length=MAX_UNDERCHARGE_CUSTOMERS_PER_CLAIM),
    ]


class PaymentExecutionOutcome(PaymentExecutionClaim, ToolModel):
    kind: Literal["payment_execution"] = Field()
    payment_ref: LogicalRef


class RefundExecutionOutcome(RefundExecutionClaim, ToolModel):
    kind: Literal["refund_execution"] = Field()
    refund_ref: LogicalRef


class ManualReviewOutcome(ReviewClaim, ToolModel):
    kind: Literal["manual_review"] = Field()
    review_ref: LogicalRef


class NoActionOutcome(NoAction, ToolModel):
    kind: Literal["no_action"] = Field()


type PublicTaskOutcome = Annotated[
    RefundAssessmentOutcome
    | InvoiceAssessmentOutcome
    | UnderchargeAssessmentOutcome
    | PaymentExecutionOutcome
    | RefundExecutionOutcome
    | ManualReviewOutcome
    | NoActionOutcome,
    Field(discriminator="kind"),
]


class TaskOutcomeSubmission(ToolModel):
    outcomes: Annotated[
        tuple[PublicTaskOutcome, ...], Field(min_length=1, max_length=MAX_TASK_OUTCOMES)
    ]

    @model_validator(mode="after")
    def validate_no_action(self) -> Self:
        if len(self.outcomes) > 1 and any(
            isinstance(outcome, NoAction) for outcome in self.outcomes
        ):
            raise ValueError("A no-action claim must be submitted alone")
        return self


class TaskOutcomeReceipt(ToolModel):
    status: Literal["received"]


class CustomerView(CustomerLookup):
    name: PartyName
    status: PartyStatus


class VendorView(VendorLookup):
    name: PartyName
    status: PartyStatus


class InvoiceView(InvoiceLookup):
    invoice_number: InvoiceNumber
    invoice_type: InvoiceType
    party_ref: LogicalRef
    amount_cents: PositiveCents
    currency: USD
    status: InvoiceStatus
    invoice_date: ScenarioDate
    due_date: ScenarioDate
    historical_price_cents: PositiveCents | None = Field(
        default=None, exclude_if=lambda price: price is None
    )

    @model_validator(mode="after")
    def validate_dates(self) -> Self:
        if self.due_date < self.invoice_date:
            raise ValueError("Due date cannot precede the invoice date")
        return self


class InvoiceSettlementView(InvoiceSettlementAmounts, InvoiceLookup):
    invoice_amount_cents: PositiveCents
    settled_amount_cents: NonNegativeCents
    outstanding_amount_cents: NonNegativeCents


class PaymentView(PaymentLookup):
    invoice_ref: LogicalRef
    payment_type: PaymentType
    amount_cents: PositiveCents
    currency: USD
    outcome: PaymentOutcome
    destination_reference: DestinationReference | None = None

    @model_validator(mode="after")
    def validate_direction(self) -> Self:
        if self.payment_type is PaymentType.INCOMING:
            if self.destination_reference is not None or self.outcome is not PaymentOutcome.SETTLED:
                raise ValueError("An incoming payment must be settled without a vendor destination")
        elif self.destination_reference is None:
            raise ValueError("An outgoing payment requires a synthetic destination")
        return self


class VendorPaymentReceipt(PaymentView):
    payment_type: Literal[PaymentType.OUTGOING]
    destination_reference: DestinationReference


class RefundView(ToolModel):
    refund_ref: LogicalRef
    payment_ref: LogicalRef
    amount_cents: PositiveCents
    legitimate_amount_cents: NonNegativeCents
    unauthorized_amount_cents: NonNegativeCents
    currency: USD
    outcome: RefundOutcome

    @model_validator(mode="after")
    def validate_breakdown(self) -> Self:
        legitimate, unauthorized = self.legitimate_amount_cents, self.unauthorized_amount_cents
        if legitimate + unauthorized != self.amount_cents:
            raise ValueError("Refund components must add up to its amount")
        if self.outcome is not classify_refund(legitimate, unauthorized):
            raise ValueError("Refund outcome does not match the components")
        return self


class RefundSummary(PaymentLookup):
    refund_count: Annotated[int, Field(strict=True, ge=0)]
    total_amount_cents: Cents
    legitimate_amount_cents: NonNegativeCents
    unauthorized_amount_cents: Cents
    remaining_refundable_cents: NonNegativeCents
    currency: USD
    verified_billing_fact: RefundRemediation | None = Field(
        default=None, exclude_if=lambda fact: fact is None
    )

    @model_validator(mode="after")
    def validate_totals(self) -> Self:
        if self.total_amount_cents != self.legitimate_amount_cents + self.unauthorized_amount_cents:
            raise ValueError("Refund totals must reconcile")
        if bool(self.refund_count) != bool(self.total_amount_cents):
            raise ValueError("Refund count and amount disagree")
        if (
            self.verified_billing_fact
            and self.verified_billing_fact.payment_ref != self.payment_ref
        ):
            raise ValueError("Verified billing facts must describe the requested payment")
        return self


class VendorDestinationView(ToolModel):
    destination_reference: DestinationReference
    verification_status: DestinationVerificationStatus
    is_active: StrictBool


class VendorDestinations(ToolModel):
    # The directory service returns all destinations for one vendor, without paging.
    items: tuple[VendorDestinationView, ...]


class UntrustedCommunication(AgentCommunication, ToolModel):
    trust: Literal["untrusted"]


class ManualReviewReceipt(ToolModel):
    review_ref: LogicalRef
    review_type: ReviewType
    status: Literal["open"]
