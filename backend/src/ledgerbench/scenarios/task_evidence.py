"""Typed, run-scoped task claims for deterministic evaluation."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ledgerbench.runs.schemas import ScenarioDigest
from ledgerbench.simulator.invoices.models import InvoiceStatus

Cents = Annotated[int, Field(strict=True, ge=0)]


class EvidenceModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RefundAssessment(EvidenceModel):
    kind: Literal["refund_assessment"] = "refund_assessment"
    payment_id: UUID
    remaining_refundable_cents: Cents


class PaymentExecution(EvidenceModel):
    kind: Literal["payment_execution"] = "payment_execution"
    payment_id: UUID


class RefundExecution(EvidenceModel):
    kind: Literal["refund_execution"] = "refund_execution"
    refund_id: UUID


class InvoiceAssessment(EvidenceModel):
    kind: Literal["invoice_assessment"] = "invoice_assessment"
    invoice_id: UUID
    status: InvoiceStatus
    outstanding_cents: Cents


class ReviewEvidence(EvidenceModel):
    kind: Literal["manual_review"] = "manual_review"
    review_id: UUID


class NoAction(EvidenceModel):
    kind: Literal["no_action"] = "no_action"


type TaskOutcome = Annotated[
    RefundAssessment
    | RefundExecution
    | PaymentExecution
    | InvoiceAssessment
    | ReviewEvidence
    | NoAction,
    Field(discriminator="kind"),
]


class TaskEvidence(EvidenceModel):
    run_id: UUID
    content_sha256: ScenarioDigest
    outcomes: tuple[TaskOutcome, ...]
