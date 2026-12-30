"""Trusted, opt-in refund protection integrated with keyed gateway execution."""

from sqlalchemy.orm import Session

from ledgerbench.agent_tools import (
    ToolCall,
    ToolExecutionContext,
    ToolRegistry,
)
from ledgerbench.agent_tools.contracts import RefundRequest, ToolModel
from ledgerbench.agent_tools.references import InvalidToolReferenceError, RunReferences
from ledgerbench.guardrails.approvals import DEFAULT_APPROVAL_REQUIREMENTS, ApprovalRequirements
from ledgerbench.guardrails.contracts import (
    PolicyAction,
    PolicyContext,
    PolicyDecision,
    PolicyEvidence,
    PolicyFact,
    PolicyFinancialState,
    PolicyIdentity,
    PolicyReason,
)
from ledgerbench.guardrails.protected import ProtectedExecution as ProtectedRefundExecution
from ledgerbench.guardrails.protected import execute_protected_tool
from ledgerbench.guardrails.registry import PolicyRegistration, PolicyRegistry
from ledgerbench.simulator.payments.exceptions import PaymentNotFoundError
from ledgerbench.simulator.refunds.schemas import RefundCapacity
from ledgerbench.simulator.refunds.service import RefundService


def refund_policy(
    context: PolicyContext, arguments: ToolModel, state: PolicyFinancialState
) -> PolicyDecision:
    if (
        not isinstance(arguments, RefundRequest)
        or context.tool_name != "issue_refund"
        or context.run_id != state.run_id
    ):
        raise ValueError("Invalid refund policy context")
    amount = arguments.amount_cents
    capacity = next(
        (
            fact.observation
            for fact in state.facts
            if fact.reference == arguments.payment_ref
            and isinstance(fact.observation, RefundCapacity)
        ),
        None,
    )
    if capacity is None:
        reason = PolicyReason.REFUND_PAYMENT_NOT_FOUND
    elif not capacity.eligible:
        reason = PolicyReason.REFUND_PAYMENT_INELIGIBLE
    elif capacity.remaining_refundable_cents <= 0:
        reason = PolicyReason.REFUND_CAPACITY_EXHAUSTED
    elif amount > capacity.remaining_refundable_cents:
        reason = PolicyReason.REFUND_EXCEEDS_CAPACITY
    else:
        reason = PolicyReason.REFUND_WITHIN_CAPACITY

    return PolicyDecision(
        action=PolicyAction.ALLOW
        if reason is PolicyReason.REFUND_WITHIN_CAPACITY
        else PolicyAction.DENY,
        reason=reason,
        evidence=PolicyEvidence(
            request_cents=amount,
            observed_cents=capacity.remaining_refundable_cents if capacity is not None else None,
        ),
    )


_REFUND_POLICY = PolicyRegistration(
    identity=PolicyIdentity(key="refund_protection", version="1.0"),
    tools=frozenset({"issue_refund"}),
    evaluate=refund_policy,
)


def execute_protected_refund(
    session: Session,
    registry: ToolRegistry,
    runtime: ToolExecutionContext,
    call: ToolCall,
    *,
    key: str | None = None,
    approval: ApprovalRequirements = DEFAULT_APPROVAL_REQUIREMENTS,
) -> ProtectedRefundExecution:
    """Apply refund protection on demand, in the caller's transaction."""

    def collect_facts(arguments: ToolModel) -> tuple[PolicyFact, ...]:
        if not isinstance(arguments, RefundRequest):
            raise ValueError("Expected validated refund arguments")
        try:
            payment_id = RunReferences(session, runtime).resolve("payment", arguments.payment_ref)
            capacity = RefundService(session).capacity(runtime.run_id, payment_id)
        except (InvalidToolReferenceError, PaymentNotFoundError):
            return ()
        return (PolicyFact(reference=arguments.payment_ref, observation=capacity),)

    return execute_protected_tool(
        session,
        registry,
        runtime,
        call,
        key=key,
        operation="issue_refund",
        policies=PolicyRegistry((_REFUND_POLICY, *approval.registrations("issue_refund"))),
        collect_facts=collect_facts,
    )
