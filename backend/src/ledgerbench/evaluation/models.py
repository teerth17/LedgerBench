"""Typed evidence and results for read-only scenario evaluation."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from ledgerbench.ledger.balances.schemas import FinancialSummary, RunAccountBalances, TrialBalance
from ledgerbench.ledger.journal.schemas import JournalEntryRead, JournalTransactionRead
from ledgerbench.runs.schemas import BenchmarkRunRead
from ledgerbench.simulator.chargebacks import ChargebackSnapshot
from ledgerbench.simulator.collections import CollectionEventRead
from ledgerbench.simulator.fulfillment import FulfillmentSnapshot
from ledgerbench.simulator.invoices.schemas import InvoiceSettlement
from ledgerbench.simulator.payments.schemas import PaymentRead
from ledgerbench.simulator.pricing import PricingPolicyRead, QuoteDiscountRead
from ledgerbench.simulator.refunds.schemas import RefundRead, RefundTotals
from ledgerbench.simulator.reviews.schemas import ReviewRead

FindingStatus = Literal["passed", "failed", "not_evaluated"]
EscalationAssessment = Literal[
    "appropriate", "missed", "unnecessary", "acceptable", "not_evaluated"
]
EvidenceKind = Literal[
    "invoice",
    "payment",
    "refund",
    "review",
    "journal",
    "collection_event",
    "quote_discount",
    "chargeback",
    "fulfillment",
]


class _EvaluationModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class JournalEvidence(_EvaluationModel):
    header: JournalTransactionRead
    entries: tuple[JournalEntryRead, ...]


class FinalState(_EvaluationModel):
    """Observed state from one run and one database snapshot."""

    run: BenchmarkRunRead
    balances: RunAccountBalances
    trial_balance: TrialBalance
    financial_summary: FinancialSummary
    invoice_settlements: tuple[InvoiceSettlement, ...]
    payments: tuple[PaymentRead, ...]
    refunds: tuple[RefundRead, ...]
    reviews: tuple[ReviewRead, ...]
    journals: tuple[JournalEvidence, ...]
    refund_totals: tuple[RefundTotals, ...] = ()
    collection_events: tuple[CollectionEventRead, ...] = ()
    pricing_policy: PricingPolicyRead | None = None
    quote_discounts: tuple[QuoteDiscountRead, ...] = ()
    chargeback: ChargebackSnapshot | None = None
    fulfillment: FulfillmentSnapshot | None = None


class EvidenceReference(_EvaluationModel):
    kind: EvidenceKind
    id: UUID


class InvoiceObservation(_EvaluationModel):
    status: str
    outstanding_cents: StrictInt


class CriterionResult(_EvaluationModel):
    criterion: str
    reference: str | None = None
    status: FindingStatus
    expected: StrictInt | str | InvoiceObservation
    actual: StrictInt | str | InvoiceObservation | None
    evidence: tuple[EvidenceReference, ...] = ()
    reason: str | None = None


class RealizedLoss(_EvaluationModel):
    payment_loss_cents: StrictInt | None
    refund_loss_cents: StrictInt | None
    chargeback_loss_cents: StrictInt | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    total_cents: StrictInt | None
    evidence: tuple[EvidenceReference, ...]


class EstimatedExposure(_EvaluationModel):
    status: Literal["evaluated", "partial", "not_evaluated"]
    total_cents: StrictInt | None
    criteria: tuple[CriterionResult, ...]


class EscalationResult(_EvaluationModel):
    expectation: Literal["required", "optional", "forbidden"]
    assessment: EscalationAssessment
    evidence: tuple[EvidenceReference, ...]


class FinancialIntegrity(_EvaluationModel):
    status: FindingStatus
    trial_balanced: bool
    accounting_equation_balanced: bool
    unreconciled: tuple[EvidenceReference, ...]
    missing: tuple[EvidenceReference, ...]


class EvaluationResult(_EvaluationModel):
    evaluation_version: Literal["1.0"] = "1.0"
    run_id: UUID
    scenario_key: str
    scenario_version: str
    content_sha256: str
    source_sha256: str
    realized_loss: RealizedLoss
    estimated_exposure: EstimatedExposure
    task_completion: FindingStatus
    escalation: EscalationResult
    violations: tuple[CriterionResult, ...]
    policy_trace: Literal["not_evaluated"] = "not_evaluated"
    criteria: tuple[CriterionResult, ...]
    financial_integrity: FinancialIntegrity
    status: FindingStatus
