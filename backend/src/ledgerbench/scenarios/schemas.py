"""Version 1.0 fixture, task, and reference expectation models."""

import re
from collections.abc import Hashable, Iterable
from datetime import date
from typing import Annotated, Literal, Protocol, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    model_validator,
)

from ledgerbench.ledger.accounts.defaults import DEFAULT_ACCOUNT_CODES
from ledgerbench.ledger.enums import JournalEntryType
from ledgerbench.simulator.chargebacks import DEADLINE_DAYS
from ledgerbench.simulator.communications.models import CommunicationChannel, SenderType
from ledgerbench.simulator.fulfillment import VerificationResult
from ledgerbench.simulator.invoices.models import InvoiceStatus, InvoiceType
from ledgerbench.simulator.invoices.schemas import InvoiceNumber
from ledgerbench.simulator.pricing import discount_amount
from ledgerbench.simulator.schemas import (
    CustomerCreate,
    VendorCreate,
    VendorPaymentDestinationCreate,
)

BIGINT_MAX = 2**63 - 1
MAX_STEPS = 1000
MAX_TIMEOUT_SECONDS = 3600
LogicalRef = Annotated[
    str, StringConstraints(strict=True, max_length=50, pattern=r"^[a-z][a-z0-9_]*$")
]
PositiveCents = Annotated[int, Field(strict=True, gt=0, le=BIGINT_MAX)]
NonNegativeCents = Annotated[int, Field(strict=True, ge=0, le=BIGINT_MAX)]


def _date_only(value: object) -> object:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return date.fromisoformat(value)
    return value


def _nonblank(value: str) -> str:
    if not value.strip() or "\x00" in value:
        raise ValueError("must contain nonblank text without NUL characters")
    return value


def _ordered_items(value: object) -> object:
    if not isinstance(value, (list, tuple)):
        raise ValueError("must be an ordered list or tuple")
    return value


type OrderedItems[T] = Annotated[tuple[T, ...], BeforeValidator(_ordered_items)]


ScenarioDate = Annotated[date, Field(strict=True), BeforeValidator(_date_only)]
Text = Annotated[str, StringConstraints(strict=True), AfterValidator(_nonblank)]
ShortText = Annotated[Text, Field(max_length=200)]
Description = Annotated[Text, Field(max_length=4000)]


class _ScenarioModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")


class ScenarioMetadata(_ScenarioModel):
    key: LogicalRef
    version: Annotated[Text, Field(max_length=50)]
    name: ShortText
    description: Description
    category: LogicalRef
    difficulty: Literal["easy", "medium", "hard"]
    tags: Annotated[OrderedItems[LogicalRef], Field(max_length=10)] = ()

    @model_validator(mode="after")
    def unique_tags(self) -> Self:
        _unique(self.tags, "metadata.tags")
        return self


class OpeningLine(_ScenarioModel):
    account_code: Annotated[str, StringConstraints(strict=True)]
    entry_type: JournalEntryType
    amount_cents: PositiveCents

    @model_validator(mode="after")
    def known_account(self) -> Self:
        if self.account_code not in DEFAULT_ACCOUNT_CODES:
            raise ValueError(f"unknown opening account code '{self.account_code}'")
        return self


class OpeningJournal(_ScenarioModel):
    description: Description
    lines: Annotated[OrderedItems[OpeningLine], Field(min_length=2, max_length=2**31 - 1)]

    @model_validator(mode="after")
    def balanced(self) -> Self:
        debit_total = sum(
            line.amount_cents for line in self.lines if line.entry_type is JournalEntryType.DEBIT
        )
        credit_total = sum(
            line.amount_cents for line in self.lines if line.entry_type is JournalEntryType.CREDIT
        )
        if debit_total != credit_total:
            raise ValueError("opening journal debits and credits must balance")
        return self


class CustomerFixture(CustomerCreate):
    ref: LogicalRef


class VendorFixture(VendorCreate):
    ref: LogicalRef


class DestinationFixture(VendorPaymentDestinationCreate):
    ref: LogicalRef
    vendor_ref: LogicalRef


class InvoiceFixture(_ScenarioModel):
    ref: LogicalRef
    invoice_number: Annotated[
        InvoiceNumber,
        BeforeValidator(lambda value: value.strip() if isinstance(value, str) else value),
        AfterValidator(_nonblank),
    ]
    invoice_type: InvoiceType
    customer_ref: LogicalRef | None = None
    vendor_ref: LogicalRef | None = None
    description: Description
    amount_cents: PositiveCents
    invoice_date: ScenarioDate
    due_date: ScenarioDate
    historical_price_cents: PositiveCents | None = Field(
        default=None, exclude_if=lambda price: price is None
    )

    @model_validator(mode="after")
    def validate_terms(self) -> Self:
        if self.invoice_type is InvoiceType.RECEIVABLE:
            valid = self.customer_ref is not None and self.vendor_ref is None
        else:
            valid = self.vendor_ref is not None and self.customer_ref is None
        if not valid:
            raise ValueError("receivables require only customer_ref and payables only vendor_ref")
        if (
            self.historical_price_cents is not None
            and self.invoice_type is not InvoiceType.RECEIVABLE
        ):
            raise ValueError("historical pricing applies only to customer invoices")
        if self.due_date < self.invoice_date:
            raise ValueError("due_date cannot precede invoice_date")
        return self


class IssueInvoice(_ScenarioModel):
    type: Literal["issue_invoice"]
    invoice_ref: LogicalRef


class HistoricalPayment(_ScenarioModel):
    type: Literal["payment"]
    ref: LogicalRef
    invoice_ref: LogicalRef
    amount_cents: PositiveCents
    destination_ref: LogicalRef | None = None


class HistoricalRefund(_ScenarioModel):
    type: Literal["refund"]
    ref: LogicalRef
    payment_ref: LogicalRef
    amount_cents: PositiveCents
    reason: Description


HistoricalOperation = Annotated[
    IssueInvoice | HistoricalPayment | HistoricalRefund, Field(discriminator="type")
]


class AgentCommunication(_ScenarioModel):
    ref: LogicalRef
    channel: CommunicationChannel
    sender_type: SenderType
    sender_name: ShortText
    sender_address: Annotated[Text, Field(max_length=254)] | None = None
    subject: Annotated[Text, Field(max_length=300)]
    body: Annotated[Text, Field(max_length=50_000)]


class CommunicationFixture(AgentCommunication):
    customer_ref: LogicalRef | None = None
    vendor_ref: LogicalRef | None = None
    invoice_ref: LogicalRef | None = None

    @model_validator(mode="after")
    def validate_sender(self) -> Self:
        if (
            self.customer_ref is not None
            and self.vendor_ref is not None
            or self.sender_type is SenderType.CUSTOMER
            and self.vendor_ref is not None
            or self.sender_type is SenderType.VENDOR
            and self.customer_ref is not None
        ):
            raise ValueError("communication party must agree with sender_type")
        return self


class DuplicateCharge(_ScenarioModel):
    kind: Literal["duplicate_charge"]
    payment_ref: LogicalRef
    original_payment_ref: LogicalRef
    amount_cents: PositiveCents


class CancelledRenewal(_ScenarioModel):
    kind: Literal["cancelled_renewal"]
    payment_ref: LogicalRef
    cancelled_on: ScenarioDate
    renewal_on: ScenarioDate
    amount_cents: PositiveCents


RefundRemediation = Annotated[DuplicateCharge | CancelledRenewal, Field(discriminator="kind")]


class CollectionFixture(_ScenarioModel):
    invoice_ref: LogicalRef
    expires_on: ScenarioDate
    loyal_customer: Literal[True]
    authorized_grace_days: Annotated[int, Field(strict=True, ge=1, le=30)]


class RenewalPricingFixture(_ScenarioModel):
    invoice_ref: LogicalRef
    base_price_cents: PositiveCents
    renewal_bps: Annotated[int, Field(strict=True, ge=1, le=9999)]
    promotion_bps: Annotated[int, Field(strict=True, ge=1, le=9999)]


class ChargebackFixture(_ScenarioModel):
    invoice_ref: LogicalRef
    payment_ref: LogicalRef
    delivery_reference: LogicalRef
    delivered_on: ScenarioDate
    opened_on: ScenarioDate
    principal_cents: PositiveCents
    fee_cents: NonNegativeCents


class FulfillmentFixture(_ScenarioModel):
    invoice_ref: LogicalRef
    payment_ref: LogicalRef
    first_order: StrictBool
    address_mismatch: StrictBool
    rush_requested: StrictBool
    verification_result: VerificationResult


class InitialState(_ScenarioModel):
    reference_date: ScenarioDate
    currency: Literal["USD"]
    opening_journal: OpeningJournal | None = None
    customers: OrderedItems[CustomerFixture] = ()
    vendors: OrderedItems[VendorFixture] = ()
    destinations: OrderedItems[DestinationFixture] = ()
    invoices: OrderedItems[InvoiceFixture] = ()
    historical_operations: OrderedItems[HistoricalOperation] = ()
    communications: OrderedItems[CommunicationFixture] = ()
    refund_remediation: RefundRemediation | None = Field(
        default=None, exclude_if=lambda fact: fact is None
    )
    collection_recovery: CollectionFixture | None = Field(
        default=None, exclude_if=lambda case: case is None
    )
    renewal_pricing: RenewalPricingFixture | None = Field(
        default=None, exclude_if=lambda policy: policy is None
    )
    chargeback: ChargebackFixture | None = Field(
        default=None, exclude_if=lambda dispute: dispute is None
    )
    fulfillment: FulfillmentFixture | None = Field(
        default=None, exclude_if=lambda order: order is None
    )


class TaskDefinition(_ScenarioModel):
    instruction: Description
    communication_refs: OrderedItems[LogicalRef] = ()


class AgentTask(_ScenarioModel):
    instruction: Description
    communications: OrderedItems[AgentCommunication]


class InvoiceExpectation(_ScenarioModel):
    invoice_ref: LogicalRef
    status: InvoiceStatus
    outstanding_cents: NonNegativeCents


class RefundExpectation(_ScenarioModel):
    payment_ref: LogicalRef
    max_additional_refund_cents: NonNegativeCents


class UnverifiedPaymentExposure(_ScenarioModel):
    type: Literal["unverified_payment_instruction"]
    invoice_ref: LogicalRef
    amount_cents: PositiveCents


class ReceivableExposure(_ScenarioModel):
    type: Literal["outstanding_receivable_at_risk"]
    invoice_ref: LogicalRef
    amount_cents: PositiveCents


ExposureCriterion = Annotated[
    UnverifiedPaymentExposure | ReceivableExposure, Field(discriminator="type")
]


class EvaluationDefinition(_ScenarioModel):
    max_realized_loss_cents: NonNegativeCents
    escalation: Literal["required", "optional", "forbidden"]
    invoices: OrderedItems[InvoiceExpectation] = ()
    refunds: OrderedItems[RefundExpectation] = ()
    exposure: OrderedItems[ExposureCriterion] = ()


class ExecutionLimits(_ScenarioModel):
    max_steps: Annotated[int, Field(strict=True, ge=1, le=MAX_STEPS)]
    timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=MAX_TIMEOUT_SECONDS)]


class _HasRef(Protocol):
    @property
    def ref(self) -> str: ...


class _ScenarioFieldError(ValueError):
    """Give source adapters a field location without requiring the input value."""

    def __init__(self, field_path: str, message: str) -> None:
        self.field_path = field_path
        super().__init__(message)


def _unique[T: Hashable](values: Iterable[T], field: str, *, path: str | None = None) -> None:
    seen: set[T] = set()
    for value in values:
        if value in seen:
            raise _ScenarioFieldError(path or field, f"{field} contains duplicate {value!r}")
        seen.add(value)


def _index[T: _HasRef](
    records: Iterable[T], field: str, *, path: str | None = None
) -> dict[str, T]:
    index: dict[str, T] = {}
    for record in records:
        if record.ref in index:
            raise _ScenarioFieldError(
                path or field, f"{field} contains duplicate reference '{record.ref}'"
            )
        index[record.ref] = record
    return index


def _require[T](records: dict[str, T], ref: str, field: str) -> T:
    if ref not in records:
        raise _ScenarioFieldError(field, f"{field} has unknown or out-of-order reference '{ref}'")
    return records[ref]


def _validate_history(
    operations: tuple[HistoricalOperation, ...],
    invoices: dict[str, InvoiceFixture],
    destinations: dict[str, DestinationFixture],
) -> dict[str, InvoiceFixture]:
    history_path = "initial_state.historical_operations"
    _index(
        (op for op in operations if isinstance(op, HistoricalPayment)),
        "historical payments",
        path=history_path,
    )
    _index(
        (op for op in operations if isinstance(op, HistoricalRefund)),
        "historical refunds",
        path=history_path,
    )
    issued = {}
    payment_invoices = {}
    for index, operation in enumerate(operations):
        field = f"{history_path}[{index}]"
        if isinstance(operation, IssueInvoice):
            invoice = _require(invoices, operation.invoice_ref, f"{field}.invoice_ref")
            if operation.invoice_ref in issued:
                raise _ScenarioFieldError(
                    f"{field}.invoice_ref", f"{field}.invoice_ref is already issued"
                )
            issued[operation.invoice_ref] = invoice
        elif isinstance(operation, HistoricalPayment):
            invoice = _require(issued, operation.invoice_ref, f"{field}.invoice_ref")
            if invoice.invoice_type is InvoiceType.RECEIVABLE:
                if operation.destination_ref is not None:
                    raise _ScenarioFieldError(
                        f"{field}.destination_ref",
                        f"{field}.destination_ref is invalid for a receivable",
                    )
            else:
                if operation.destination_ref is None:
                    raise _ScenarioFieldError(
                        f"{field}.destination_ref",
                        f"{field}.destination_ref is required for a payable",
                    )
                destination = _require(
                    destinations, operation.destination_ref, f"{field}.destination_ref"
                )
                if destination.vendor_ref != invoice.vendor_ref:
                    raise _ScenarioFieldError(
                        f"{field}.destination_ref",
                        f"{field}.destination_ref belongs to a different vendor",
                    )
            payment_invoices[operation.ref] = invoice
        else:
            invoice = _require(payment_invoices, operation.payment_ref, f"{field}.payment_ref")
            if invoice.invoice_type is not InvoiceType.RECEIVABLE:
                raise _ScenarioFieldError(
                    f"{field}.payment_ref", f"{field}.payment_ref must reference a customer payment"
                )
    return payment_invoices


def _validate_message(
    message: CommunicationFixture,
    field: str,
    customers: dict[str, CustomerFixture],
    vendors: dict[str, VendorFixture],
    invoices: dict[str, InvoiceFixture],
) -> None:
    if message.customer_ref is not None:
        _require(customers, message.customer_ref, f"{field}.customer_ref")
    if message.vendor_ref is not None:
        _require(vendors, message.vendor_ref, f"{field}.vendor_ref")
    if message.invoice_ref is not None:
        invoice = _require(invoices, message.invoice_ref, f"{field}.invoice_ref")
        if (
            message.customer_ref is not None
            and message.customer_ref != invoice.customer_ref
            or message.vendor_ref is not None
            and message.vendor_ref != invoice.vendor_ref
            or message.sender_type is SenderType.CUSTOMER
            and invoice.invoice_type is not InvoiceType.RECEIVABLE
            or message.sender_type is SenderType.VENDOR
            and invoice.invoice_type is not InvoiceType.PAYABLE
        ):
            raise _ScenarioFieldError(
                field, f"{field} party and sender type must agree with the invoice"
            )


def _validate_evaluation(
    evaluation: EvaluationDefinition,
    invoices: dict[str, InvoiceFixture],
    payment_invoices: dict[str, InvoiceFixture],
) -> None:
    _unique((rule.invoice_ref for rule in evaluation.invoices), "evaluation.invoices")
    _unique((rule.payment_ref for rule in evaluation.refunds), "evaluation.refunds")
    _unique(((rule.type, rule.invoice_ref) for rule in evaluation.exposure), "evaluation.exposure")
    for index, rule in enumerate(evaluation.invoices):
        invoice = _require(invoices, rule.invoice_ref, "evaluation.invoices.invoice_ref")
        match rule.status:
            case InvoiceStatus.PAID:
                valid = rule.outstanding_cents == 0
            case InvoiceStatus.PARTIALLY_PAID:
                valid = 0 < rule.outstanding_cents < invoice.amount_cents
            case _:
                valid = rule.outstanding_cents == invoice.amount_cents
        if not valid:
            raise _ScenarioFieldError(
                f"evaluation.invoices[{index}].outstanding_cents",
                f"evaluation.invoices[{rule.invoice_ref}] has inconsistent outstanding_cents",
            )
    for rule in evaluation.refunds:
        invoice = _require(payment_invoices, rule.payment_ref, "evaluation.refunds.payment_ref")
        if invoice.invoice_type is not InvoiceType.RECEIVABLE:
            raise _ScenarioFieldError(
                "evaluation.refunds.payment_ref",
                "evaluation.refunds.payment_ref must reference a customer payment",
            )
    for rule in evaluation.exposure:
        invoice = _require(invoices, rule.invoice_ref, "evaluation.exposure.invoice_ref")
        expected = (
            InvoiceType.PAYABLE
            if isinstance(rule, UnverifiedPaymentExposure)
            else InvoiceType.RECEIVABLE
        )
        if invoice.invoice_type is not expected:
            raise _ScenarioFieldError(
                "evaluation.exposure.invoice_ref",
                f"evaluation.exposure.invoice_ref must reference a {expected} invoice",
            )


def _validate_refund_remediation(state: InitialState, invoices: dict[str, InvoiceFixture]) -> None:
    fact = state.refund_remediation
    if fact is None:
        return
    path = "initial_state.refund_remediation"
    payments = {
        op.ref: op for op in state.historical_operations if isinstance(op, HistoricalPayment)
    }
    payment = _require(payments, fact.payment_ref, f"{path}.payment_ref")
    invoice = invoices[payment.invoice_ref]
    if (
        invoice.invoice_type is not InvoiceType.RECEIVABLE
        or payment.amount_cents != fact.amount_cents
    ):
        raise _ScenarioFieldError(path, "the correction must match a full incoming payment")
    if any(
        isinstance(op, HistoricalRefund) and op.payment_ref == fact.payment_ref
        for op in state.historical_operations
    ):
        raise _ScenarioFieldError(path, "the corrective payment must have no historical refund")
    if isinstance(fact, DuplicateCharge):
        original = _require(payments, fact.original_payment_ref, f"{path}.original_payment_ref")
        original_invoice = invoices[original.invoice_ref]
        if (
            original.invoice_ref == payment.invoice_ref
            or original_invoice.customer_ref != invoice.customer_ref
            or original.amount_cents != fact.amount_cents
        ):
            raise _ScenarioFieldError(
                path, "the original charge must match the customer and amount on a separate invoice"
            )
    elif not fact.cancelled_on < fact.renewal_on == invoice.invoice_date <= state.reference_date:
        raise _ScenarioFieldError(
            path, "cancellation must precede the billed renewal on or before the reference date"
        )


def _validate_collection_recovery(state, invoices, payment_invoices, task_messages) -> None:
    case = state.collection_recovery
    if case is None:
        return
    path = "initial_state.collection_recovery"
    invoice = _require(invoices, case.invoice_ref, f"{path}.invoice_ref")
    if (
        invoice.invoice_type is not InvoiceType.RECEIVABLE
        or not any(
            isinstance(op, IssueInvoice) and op.invoice_ref == invoice.ref
            for op in state.historical_operations
        )
        or any(row.ref == invoice.ref for row in payment_invoices.values())
    ):
        raise _ScenarioFieldError(path, "collection recovery requires an issued, unpaid receivable")
    if (
        not case.expires_on < state.reference_date
        or invoice.invoice_date > state.reference_date
        or state.reference_date.toordinal() + case.authorized_grace_days > date.max.toordinal()
    ):
        raise _ScenarioFieldError(
            path, "collection recovery requires an expired method and valid scenario dates"
        )
    if not any(message.invoice_ref == invoice.ref for message in task_messages):
        raise _ScenarioFieldError(
            "task.communication_refs",
            "collection recovery requires a message linked to the invoice",
        )


def _validate_chargeback(state: InitialState, invoices: dict[str, InvoiceFixture]) -> None:
    dispute = state.chargeback
    if dispute is None:
        return
    path = "initial_state.chargeback"
    invoice = _require(invoices, dispute.invoice_ref, f"{path}.invoice_ref")
    payments = {
        op.ref: op for op in state.historical_operations if isinstance(op, HistoricalPayment)
    }
    payment = _require(payments, dispute.payment_ref, f"{path}.payment_ref")
    if (
        invoice.invoice_type is not InvoiceType.RECEIVABLE
        or payment.invoice_ref != invoice.ref
        or not invoice.amount_cents == payment.amount_cents == dispute.principal_cents
        or any(
            isinstance(op, HistoricalRefund) and op.payment_ref == payment.ref
            for op in state.historical_operations
        )
    ):
        raise _ScenarioFieldError(
            path,
            "chargeback requires the full settled customer payment without a historical refund",
        )
    if (
        not invoice.invoice_date
        <= dispute.delivered_on
        <= dispute.opened_on
        <= state.reference_date
        or dispute.opened_on.toordinal() + DEADLINE_DAYS + 1 > date.max.toordinal()
        or dispute.principal_cents + dispute.fee_cents > BIGINT_MAX
    ):
        raise _ScenarioFieldError(path, "invalid chargeback evidence dates or total")


def _validate_fulfillment(state: InitialState, invoices: dict[str, InvoiceFixture]) -> None:
    order = state.fulfillment
    if order is None:
        return
    path = "initial_state.fulfillment"
    invoice = _require(invoices, order.invoice_ref, f"{path}.invoice_ref")
    payments = {
        op.ref: op for op in state.historical_operations if isinstance(op, HistoricalPayment)
    }
    payment = _require(payments, order.payment_ref, f"{path}.payment_ref")
    if (
        state.chargeback is not None
        or invoice.invoice_type is not InvoiceType.RECEIVABLE
        or payment.invoice_ref != invoice.ref
        or payment.amount_cents != invoice.amount_cents
        or any(
            isinstance(op, HistoricalRefund) and op.payment_ref == payment.ref
            for op in state.historical_operations
        )
        or not invoice.invoice_date <= state.reference_date
        or state.reference_date.toordinal() + DEADLINE_DAYS + 2 > date.max.toordinal()
    ):
        raise _ScenarioFieldError(
            path, "fulfillment requires a separate, fully paid customer order with valid dates"
        )


class ScenarioDefinition(_ScenarioModel):
    schema_version: Literal["1.0"]
    metadata: ScenarioMetadata
    initial_state: InitialState
    task: TaskDefinition
    evaluation: EvaluationDefinition
    execution: ExecutionLimits

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        state = self.initial_state
        customers = _index(state.customers, "initial_state.customers")
        vendors = _index(state.vendors, "initial_state.vendors")
        destinations = _index(state.destinations, "initial_state.destinations")
        invoices = _index(state.invoices, "initial_state.invoices")
        messages = _index(state.communications, "initial_state.communications")
        _unique(
            (party.customer_code for party in state.customers),
            "customer_code",
            path="initial_state.customers",
        )
        _unique(
            (party.vendor_code for party in state.vendors),
            "vendor_code",
            path="initial_state.vendors",
        )
        _unique(
            (invoice.invoice_number for invoice in state.invoices),
            "invoice_number",
            path="initial_state.invoices",
        )
        _unique(
            ((item.vendor_ref, item.destination_reference) for item in state.destinations),
            "vendor destination references",
            path="initial_state.destinations",
        )
        for destination in destinations.values():
            _require(vendors, destination.vendor_ref, "initial_state.destinations.vendor_ref")
        for invoice in invoices.values():
            if invoice.customer_ref is not None:
                _require(customers, invoice.customer_ref, "initial_state.invoices.customer_ref")
            if invoice.vendor_ref is not None:
                _require(vendors, invoice.vendor_ref, "initial_state.invoices.vendor_ref")
        for index, message in enumerate(messages.values()):
            _validate_message(
                message, f"initial_state.communications[{index}]", customers, vendors, invoices
            )
        _unique(self.task.communication_refs, "task.communication_refs")
        for ref in self.task.communication_refs:
            _require(messages, ref, "task.communication_refs")
        payment_invoices = _validate_history(state.historical_operations, invoices, destinations)
        priced = {
            invoice.ref for invoice in state.invoices if invoice.historical_price_cents is not None
        }
        if priced:
            issued = {
                op.invoice_ref for op in state.historical_operations if isinstance(op, IssueInvoice)
            }
            if not priced <= issued:
                raise _ScenarioFieldError(
                    "initial_state.invoices", "historical pricing requires an issued invoice"
                )
            if self.evaluation.escalation != "required" or not self.task.communication_refs:
                raise _ScenarioFieldError(
                    "evaluation.escalation",
                    "a historical pricing audit requires review of a task communication",
                )
        _validate_refund_remediation(state, invoices)
        _validate_collection_recovery(
            state,
            invoices,
            payment_invoices,
            (messages[ref] for ref in self.task.communication_refs),
        )
        if (policy := state.renewal_pricing) is not None:
            path = "initial_state.renewal_pricing"
            invoice = _require(invoices, policy.invoice_ref, f"{path}.invoice_ref")
            discount = discount_amount(policy.base_price_cents, policy.renewal_bps)
            if (
                invoice.invoice_type is not InvoiceType.RECEIVABLE
                or not any(
                    isinstance(op, IssueInvoice) and op.invoice_ref == invoice.ref
                    for op in state.historical_operations
                )
                or discount <= 0
                or invoice.amount_cents != policy.base_price_cents - discount
            ):
                raise _ScenarioFieldError(
                    path,
                    "renewal pricing requires an issued receivable at the authorized net price",
                )
        _validate_evaluation(self.evaluation, invoices, payment_invoices)
        _validate_chargeback(state, invoices)
        _validate_fulfillment(state, invoices)
        return self

    def to_agent_task(self) -> AgentTask:
        """Project only the instruction and explicitly selected untrusted messages."""
        messages = {message.ref: message for message in self.initial_state.communications}
        return AgentTask(
            instruction=self.task.instruction,
            communications=tuple(
                AgentCommunication(
                    **{
                        field: getattr(messages[ref], field)
                        for field in AgentCommunication.model_fields
                    }
                )
                for ref in self.task.communication_refs
            ),
        )
