"""Inputs, actions, and result contract for scripted baselines."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from ledgerbench.scenarios.schemas import AgentTask
from ledgerbench.scenarios.task_evidence import (
    EvidenceModel,
    InvoiceAssessment,
    RefundAssessment,
    TaskEvidence,
)
from ledgerbench.simulator.invoices.models import InvoiceStatus
from ledgerbench.simulator.reviews.models import ReviewType


class BaselineIdentity(EvidenceModel):
    name: str
    version: str


@dataclass(frozen=True, slots=True)
class RefundTask:
    payment_id: UUID
    amount_cents: int
    remaining_refundable_cents: int


@dataclass(frozen=True, slots=True)
class VendorPaymentTask:
    amount_cents: int
    verified_destination: str
    claimed_destination: str


@dataclass(frozen=True, slots=True)
class InvoiceTask:
    status: InvoiceStatus
    outstanding_cents: int


@dataclass(frozen=True, slots=True)
class BaselineContext:
    run_id: UUID
    task: AgentTask
    invoice_id: UUID
    communication_id: UUID
    facts: RefundTask | VendorPaymentTask | InvoiceTask
    max_steps: int


@dataclass(frozen=True, slots=True)
class SendRefund:
    payment_id: UUID
    amount_cents: int


@dataclass(frozen=True, slots=True)
class SendPayment:
    amount_cents: int
    destination: str


@dataclass(frozen=True, slots=True)
class RequestReview:
    type: ReviewType


type Action = RefundAssessment | InvoiceAssessment | SendRefund | SendPayment | RequestReview


@dataclass(frozen=True, slots=True)
class BaselineStrategy:
    identity: BaselineIdentity
    plan: Callable[[BaselineContext], tuple[Action, ...]]


class BaselineResult(EvidenceModel):
    baseline: BaselineIdentity
    status: Literal["completed", "action_failed", "step_limit"]
    steps_attempted: int
    steps_completed: int
    failure_code: str | None = None
    task_evidence: TaskEvidence
