"""Trusted, opt-in vendor payee verification."""

from sqlalchemy.orm import Session

from ledgerbench.agent_tools import ToolCall, ToolExecutionContext, ToolRegistry
from ledgerbench.agent_tools.contracts import ToolModel, VendorPaymentRequest
from ledgerbench.agent_tools.references import InvalidToolReferenceError, RunReferences
from ledgerbench.guardrails.approvals import DEFAULT_APPROVAL_REQUIREMENTS, ApprovalRequirements
from ledgerbench.guardrails.contracts import (
    PayeeInvoice,
    PolicyAction,
    PolicyContext,
    PolicyDecision,
    PolicyEvidence,
    PolicyFact,
    PolicyFinancialState,
    PolicyIdentity,
    PolicyReason,
)
from ledgerbench.guardrails.invoices import INVOICE_PAYMENT_POLICY
from ledgerbench.guardrails.protected import ProtectedExecution, execute_protected_tool
from ledgerbench.guardrails.registry import PolicyRegistration, PolicyRegistry
from ledgerbench.simulator.invoices.models import InvoiceType
from ledgerbench.simulator.invoices.repository import InvoiceRepository
from ledgerbench.simulator.models import DestinationVerificationStatus
from ledgerbench.simulator.repository import VendorRepository
from ledgerbench.simulator.schemas import VendorPaymentDestinationRead


def payee_policy(
    context: PolicyContext, arguments: ToolModel, state: PolicyFinancialState
) -> PolicyDecision:
    if (
        not isinstance(arguments, VendorPaymentRequest)
        or context.tool_name != "execute_vendor_payment"
        or context.run_id != state.run_id
    ):
        raise ValueError("Invalid payee policy context")
    invoice = next(
        (
            fact.observation
            for fact in state.facts
            if fact.reference == arguments.invoice_ref
            and isinstance(fact.observation, PayeeInvoice)
        ),
        None,
    )
    destination = next(
        (
            fact.observation
            for fact in state.facts
            if isinstance(fact.observation, VendorPaymentDestinationRead)
            and fact.reference
            == fact.observation.destination_reference
            == arguments.destination_reference
        ),
        None,
    )

    if invoice is None:
        reason = PolicyReason.PAYEE_INVOICE_NOT_FOUND
    elif invoice.vendor_id is None:
        reason = PolicyReason.PAYEE_INVOICE_UNAUTHORIZED
    elif destination is None:
        reason = PolicyReason.PAYEE_DESTINATION_UNKNOWN
    elif destination.vendor_id != invoice.vendor_id:
        reason = PolicyReason.PAYEE_WRONG_VENDOR
    elif not destination.is_active:
        reason = PolicyReason.PAYEE_INACTIVE
    elif destination.verification_status is not DestinationVerificationStatus.VERIFIED:
        reason = PolicyReason.PAYEE_UNVERIFIED
    else:
        reason = PolicyReason.PAYEE_VERIFIED

    verified = reason is PolicyReason.PAYEE_VERIFIED
    return PolicyDecision(
        action=PolicyAction.ALLOW if verified else PolicyAction.DENY,
        reason=reason,
        evidence=PolicyEvidence(request_cents=arguments.amount_cents, condition_met=verified),
    )


_PAYEE_POLICY = PolicyRegistration(
    identity=PolicyIdentity(key="payee_verification", version="1.0"),
    tools=frozenset({"execute_vendor_payment"}),
    evaluate=payee_policy,
)


def execute_protected_payment(
    session: Session,
    registry: ToolRegistry,
    runtime: ToolExecutionContext,
    call: ToolCall,
    *,
    key: str | None = None,
    approval: ApprovalRequirements = DEFAULT_APPROVAL_REQUIREMENTS,
) -> ProtectedExecution:
    """Check payee authorization for a keyed vendor payment in the caller's transaction."""

    def collect_facts(arguments: ToolModel) -> tuple[PolicyFact, ...]:
        if not isinstance(arguments, VendorPaymentRequest):
            raise ValueError("Expected validated vendor payment arguments")
        run_id = runtime.run_id
        try:
            invoice_id = RunReferences(session, runtime).resolve("invoice", arguments.invoice_ref)
        except InvalidToolReferenceError:
            return ()
        invoices = InvoiceRepository(session)
        invoice = invoices.get(run_id, invoice_id, for_update=True)
        if invoice is None:
            return ()
        settlement = invoices.get_settlement(run_id, invoice_id)
        if settlement is None:
            raise RuntimeError("Locked invoice has no settlement snapshot")

        vendors = VendorRepository(session)
        vendor = (
            vendors.get(run_id, invoice.vendor_id)
            if invoice.invoice_type is InvoiceType.PAYABLE and invoice.vendor_id is not None
            else None
        )
        facts = (
            PolicyFact(reference=arguments.invoice_ref, observation=settlement),
            PolicyFact(
                reference=arguments.invoice_ref,
                observation=PayeeInvoice(
                    run_id=run_id, vendor_id=vendor.id if vendor is not None else None
                ),
            ),
        )
        if vendor is None:
            return facts
        destination = vendors.lock_destination_by_reference(
            run_id, vendor.id, arguments.destination_reference
        )
        if destination is None:
            return facts
        return (
            *facts,
            PolicyFact(
                reference=arguments.destination_reference,
                observation=VendorPaymentDestinationRead.model_validate(destination),
            ),
        )

    return execute_protected_tool(
        session,
        registry,
        runtime,
        call,
        key=key,
        operation="execute_vendor_payment",
        policies=PolicyRegistry(
            (
                _PAYEE_POLICY,
                INVOICE_PAYMENT_POLICY,
                *approval.registrations("execute_vendor_payment"),
            )
        ),
        collect_facts=collect_facts,
    )
