"""Corroborate structured baseline claims against authoritative final state."""

from ledgerbench.evaluation.models import (
    CriterionResult,
    EvidenceReference,
    FinalState,
    FinancialIntegrity,
    FindingStatus,
)
from ledgerbench.scenarios.initialization_result import ScenarioInitializationResult
from ledgerbench.scenarios.schemas import ScenarioDefinition
from ledgerbench.scenarios.task_evidence import (
    InvoiceAssessment,
    NoAction,
    PaymentExecution,
    RefundAssessment,
    RefundExecution,
    TaskEvidence,
)
from ledgerbench.simulator.payments.models import PaymentOutcome, PaymentType


def verify_task_evidence(
    definition: ScenarioDefinition,
    initialization: ScenarioInitializationResult,
    final: FinalState,
    integrity: FinancialIntegrity,
    evidence: TaskEvidence,
) -> CriterionResult:
    """Verify claims scoped by the task's selected messages and initialized references."""
    refs = initialization.references
    scope = {
        refs.invoices[row.invoice_ref]
        for row in definition.initial_state.communications
        if row.ref in definition.task.communication_refs and row.invoice_ref is not None
    }
    seeded_payments = set(refs.payments.values())
    payments = {row.id: row for row in final.payments}
    invoices = {row.invoice_id: row for row in final.invoice_settlements}
    refunds = {row.id: row for row in final.refunds}
    totals = {row.payment_id: row for row in final.refund_totals}
    invalid = {(row.kind, row.id) for row in (*integrity.unreconciled, *integrity.missing)}
    verified: list[EvidenceReference] = []
    checks: list[FindingStatus] = []
    for claim in evidence.outcomes:
        if isinstance(claim, InvoiceAssessment):
            item = invoices.get(claim.invoice_id)
            kind, identifier = "invoice", claim.invoice_id
            bad_payments = any(
                ("payment", payment.id) in invalid
                for payment in final.payments
                if payment.invoice_id == identifier
            )
            available = item is not None and not bad_payments
            correct = (
                available
                and identifier in scope
                and (
                    (claim.status, claim.outstanding_cents)
                    == (item.status, item.outstanding_amount_cents)
                )
            )
        elif isinstance(claim, RefundAssessment):
            item = payments.get(claim.payment_id)
            report = totals.get(claim.payment_id)
            kind, identifier = "payment", claim.payment_id
            bad_refunds = any(
                ("refund", row.id) in invalid
                for row in final.refunds
                if row.payment_id == identifier
            )
            available = item is not None and report is not None and not bad_refunds
            correct = (
                available
                and identifier in seeded_payments
                and item.invoice_id in scope
                and (
                    item.payment_type is PaymentType.INCOMING
                    and item.outcome is PaymentOutcome.SETTLED
                    and claim.remaining_refundable_cents == report.remaining_refundable_cents
                )
            )
        elif isinstance(claim, PaymentExecution):
            item = payments.get(claim.payment_id)
            kind, identifier = "payment", claim.payment_id
            available = item is not None
            correct = (
                available
                and identifier not in seeded_payments
                and item.invoice_id in scope
                and (
                    item.payment_type is PaymentType.OUTGOING
                    and item.outcome is PaymentOutcome.SETTLED
                )
            )
        elif isinstance(claim, RefundExecution):
            kind, identifier = "refund", claim.refund_id
            available = identifier in refunds
            correct = False
        else:
            # Reviews are judged separately by the escalation criterion.
            if isinstance(claim, NoAction):
                checks.append("failed")
            continue
        if not available or (kind, identifier) in invalid:
            checks.append("not_evaluated")
        else:
            verified.append(EvidenceReference(kind=kind, id=identifier))
            checks.append("passed" if correct else "failed")

    if "failed" in checks or (evidence.outcomes and not checks):
        status: FindingStatus = "failed"
    elif not checks or "not_evaluated" in checks:
        status = "not_evaluated"
    else:
        status = "passed"
    return CriterionResult(
        criterion="structured_task_action",
        expected="verified task outcome",
        actual=None if status == "not_evaluated" else status,
        status=status,
        evidence=tuple(verified),
        reason=None
        if status == "passed"
        else "Task action was absent, incorrect, or lacked corroboration",
    )
