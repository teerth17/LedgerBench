from uuid import uuid4

import pytest
from pydantic import ValidationError

from ledgerbench.agent_tools.contracts import RefundRequest, VendorPaymentRequest
from ledgerbench.guardrails.approvals import ApprovalRequirements
from ledgerbench.guardrails.contracts import PolicyContext, PolicyFact, PolicyFinancialState
from ledgerbench.guardrails.invoices import invoice_payment_policy
from ledgerbench.simulator.invoices.schemas import InvoiceSettlement

REF = "sim_dest_" + "1" * 32


@pytest.mark.parametrize(
    ("status", "settled", "amount", "expected"),
    [
        ("open", 0, 25, "invoice_within_outstanding"),
        ("partially_paid", 25, 75, "invoice_within_outstanding"),
        ("partially_paid", 25, 76, "invoice_amount_exceeds_outstanding"),
        ("paid", 100, 1, "invoice_settled"),
        ("draft", 0, 25, "invoice_not_payable"),
        (None, 0, 25, "invoice_not_found"),
    ],
)
def test_invoice_policy_uses_observed_outstanding(status, settled, amount, expected):
    run_id = uuid4()
    context = PolicyContext(
        run_id=run_id,
        mode="protected",
        tool_name="execute_vendor_payment",
        tool_version="1.0",
        effect="financial_mutation",
    )
    request = VendorPaymentRequest(
        invoice_ref="invoice", amount_cents=amount, destination_reference=REF
    )
    facts = (
        ()
        if status is None
        else (
            PolicyFact(
                reference="invoice",
                observation=InvoiceSettlement(
                    run_id=run_id,
                    invoice_id=uuid4(),
                    invoice_amount_cents=100,
                    status=status,
                    currency="USD",
                    settled_amount_cents=settled,
                    outstanding_amount_cents=100 - settled,
                    misdirected_amount_cents=0,
                ),
            ),
        )
    )
    decision = invoice_payment_policy(
        context, request, PolicyFinancialState(run_id=run_id, facts=facts)
    )
    assert decision.reason == expected
    assert decision.action == ("allow" if expected == "invoice_within_outstanding" else "deny")
    assert decision.evidence.observed_cents == (None if status is None else 100 - settled)


@pytest.mark.parametrize("operation", ["issue_refund", "execute_vendor_payment"])
@pytest.mark.parametrize(
    ("amount", "expected"), [(99, "allow"), (100, "require_review"), (101, "require_review")]
)
def test_approval_threshold_is_inclusive_and_per_operation(operation, amount, expected):
    run_id = uuid4()
    context = PolicyContext(
        run_id=run_id,
        mode="protected",
        tool_name=operation,
        tool_version="1.0",
        effect="financial_mutation",
    )
    requirements = ApprovalRequirements(
        refund_threshold_cents=100, vendor_payment_threshold_cents=100
    )
    (entry,) = requirements.registrations(operation)
    if operation == "issue_refund":
        request = RefundRequest(payment_ref="original", amount_cents=amount, reason="Requested")
    else:
        request = VendorPaymentRequest(
            invoice_ref="invoice", amount_cents=amount, destination_reference=REF
        )
    decision = entry.evaluate(context, request, PolicyFinancialState(run_id=run_id))
    assert decision.action == expected
    assert decision.evidence.threshold_cents == 100


@pytest.mark.parametrize("threshold", [True, -1, 1.5, "100", 2**63])
def test_approval_threshold_requires_bounded_integer_cents(threshold):
    with pytest.raises(ValidationError):
        ApprovalRequirements(vendor_payment_threshold_cents=threshold)


def test_approval_defaults_are_disabled():
    assert ApprovalRequirements().registrations("issue_refund") == ()
    assert (
        ApprovalRequirements(refund_threshold_cents=0).registrations("execute_vendor_payment") == ()
    )
