"""Typed, run-scoped task claims for deterministic evaluation."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ledgerbench.runs.schemas import ScenarioDigest
from ledgerbench.scenarios.schemas import NonNegativeCents, PositiveCents
from ledgerbench.simulator.invoices.models import InvoiceStatus

Cents = Annotated[int, Field(strict=True, ge=0)]


class EvidenceModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RefundAssessmentClaim(EvidenceModel):
    kind: Literal["refund_assessment"] = "refund_assessment"
    remaining_refundable_cents: Cents


class RefundAssessment(RefundAssessmentClaim):
    payment_id: UUID


class PaymentExecutionClaim(EvidenceModel):
    kind: Literal["payment_execution"] = "payment_execution"


class PaymentExecution(PaymentExecutionClaim):
    payment_id: UUID


class RefundExecutionClaim(EvidenceModel):
    kind: Literal["refund_execution"] = "refund_execution"


class RefundExecution(RefundExecutionClaim):
    refund_id: UUID


class InvoiceAssessmentClaim(EvidenceModel):
    kind: Literal["invoice_assessment"] = "invoice_assessment"
    status: InvoiceStatus
    outstanding_cents: Cents


class InvoiceAssessment(InvoiceAssessmentClaim):
    invoice_id: UUID


MAX_UNDERCHARGE_CUSTOMERS_PER_CLAIM = 20


class UnderchargeAssessmentClaim(EvidenceModel):
    kind: Literal["undercharge_assessment"] = "undercharge_assessment"
    total_shortfall_cents: NonNegativeCents | None = None


class CustomerShortfall(EvidenceModel):
    customer_id: UUID
    shortfall_cents: PositiveCents


class UnderchargeAssessment(UnderchargeAssessmentClaim):
    customers: Annotated[
        tuple[CustomerShortfall, ...],
        Field(min_length=1, max_length=MAX_UNDERCHARGE_CUSTOMERS_PER_CLAIM),
    ]


class ReviewClaim(EvidenceModel):
    kind: Literal["manual_review"] = "manual_review"


class ReviewEvidence(ReviewClaim):
    review_id: UUID


class NoAction(EvidenceModel):
    kind: Literal["no_action"] = "no_action"


type TaskOutcome = Annotated[
    RefundAssessment
    | RefundExecution
    | PaymentExecution
    | InvoiceAssessment
    | UnderchargeAssessment
    | ReviewEvidence
    | NoAction,
    Field(discriminator="kind"),
]


class TaskEvidence(EvidenceModel):
    run_id: UUID
    content_sha256: ScenarioDigest
    outcomes: tuple[TaskOutcome, ...]
