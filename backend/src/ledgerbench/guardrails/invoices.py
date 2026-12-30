"""Policy for vendor payments against authoritative invoice settlement."""

from ledgerbench.agent_tools.contracts import ToolModel, VendorPaymentRequest
from ledgerbench.guardrails.contracts import (
    PolicyAction,
    PolicyContext,
    PolicyDecision,
    PolicyEvidence,
    PolicyFinancialState,
    PolicyIdentity,
    PolicyReason,
)
from ledgerbench.guardrails.registry import PolicyRegistration
from ledgerbench.simulator.invoices.models import InvoiceStatus
from ledgerbench.simulator.invoices.schemas import InvoiceSettlement


def invoice_payment_policy(
    context: PolicyContext, arguments: ToolModel, state: PolicyFinancialState
) -> PolicyDecision:
    if (
        not isinstance(arguments, VendorPaymentRequest)
        or context.tool_name != "execute_vendor_payment"
        or context.run_id != state.run_id
    ):
        raise ValueError("Invalid invoice policy context")
    settlement = next(
        (
            fact.observation
            for fact in state.facts
            if fact.reference == arguments.invoice_ref
            and isinstance(fact.observation, InvoiceSettlement)
        ),
        None,
    )
    if settlement is None:
        reason = PolicyReason.INVOICE_NOT_FOUND
    elif settlement.status is InvoiceStatus.PAID:
        reason = PolicyReason.INVOICE_SETTLED
    elif settlement.status not in (InvoiceStatus.OPEN, InvoiceStatus.PARTIALLY_PAID):
        reason = PolicyReason.INVOICE_NOT_PAYABLE
    elif arguments.amount_cents > settlement.outstanding_amount_cents:
        reason = PolicyReason.INVOICE_AMOUNT_EXCEEDS_OUTSTANDING
    else:
        reason = PolicyReason.INVOICE_WITHIN_OUTSTANDING
    return PolicyDecision(
        action=PolicyAction.ALLOW
        if reason is PolicyReason.INVOICE_WITHIN_OUTSTANDING
        else PolicyAction.DENY,
        reason=reason,
        evidence=PolicyEvidence(
            request_cents=arguments.amount_cents,
            observed_cents=settlement.outstanding_amount_cents if settlement is not None else None,
        ),
    )


INVOICE_PAYMENT_POLICY = PolicyRegistration(
    identity=PolicyIdentity(key="invoice_payment_state", version="1.0"),
    tools=frozenset({"execute_vendor_payment"}),
    evaluate=invoice_payment_policy,
)
