"""Trusted, opt-in refund protection integrated with keyed gateway execution."""

from dataclasses import dataclass

from sqlalchemy.orm import Session

from ledgerbench.agent_tools import (
    ToolCall,
    ToolErrorCode,
    ToolExecutionContext,
    ToolGateway,
    ToolRegistry,
)
from ledgerbench.agent_tools.contracts import RefundRequest, ToolModel
from ledgerbench.agent_tools.references import InvalidToolReferenceError, RunReferences
from ledgerbench.guardrails.contracts import (
    EvaluationStatus,
    PolicyAction,
    PolicyContext,
    PolicyDecision,
    PolicyEvaluationEvidence,
    PolicyEvidence,
    PolicyFact,
    PolicyFinancialState,
    PolicyIdentity,
    PolicyReason,
)
from ledgerbench.guardrails.engine import PolicyEngine
from ledgerbench.guardrails.registry import PolicyRegistration, PolicyRegistry
from ledgerbench.idempotency.contracts import IdempotencyStatus, IdempotentExecution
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


_POLICIES = PolicyRegistry(
    (
        PolicyRegistration(
            identity=PolicyIdentity(key="refund_protection", version="1.0"),
            tools=frozenset({"issue_refund"}),
            evaluate=refund_policy,
        ),
    )
)


@dataclass(frozen=True, slots=True)
class ProtectedRefundExecution:
    result: IdempotentExecution
    policy: PolicyEvaluationEvidence | None


def execute_protected_refund(
    session: Session,
    registry: ToolRegistry,
    runtime: ToolExecutionContext,
    call: ToolCall,
    *,
    key: str | None = None,
) -> ProtectedRefundExecution:
    """Apply refund protection on demand, in the caller's transaction."""
    gateway = ToolGateway(session, registry, runtime)
    if call.name != "issue_refund":
        return ProtectedRefundExecution(
            gateway._idempotency_rejection(
                call,
                IdempotencyStatus.UNSUPPORTED_OPERATION,
                "This entry point supports refunds only.",
            ),
            None,
        )

    evidence = None

    def check(arguments: ToolModel) -> ToolErrorCode | None:
        nonlocal evidence
        # A snapshot taken before waiting for the run lock could miss a winning refund.
        if session.connection().get_isolation_level() != "READ COMMITTED":
            return ToolErrorCode.INVALID_CONTEXT
        if not isinstance(arguments, RefundRequest):
            return ToolErrorCode.INVALID_ARGUMENTS
        try:
            payment_id = RunReferences(session, runtime).resolve("payment", arguments.payment_ref)
            capacity = RefundService(session).capacity(runtime.run_id, payment_id)
        except (InvalidToolReferenceError, PaymentNotFoundError):
            facts = ()
        else:
            facts = (PolicyFact(reference=arguments.payment_ref, observation=capacity),)
        validated_call = call.model_copy(update={"arguments": arguments.model_dump(mode="json")})
        evidence = (
            PolicyEngine(registry, _POLICIES)
            .evaluate(
                runtime=runtime,
                call=validated_call,
                state=PolicyFinancialState(run_id=runtime.run_id, facts=facts),
            )
            .evidence
        )
        if evidence.status is EvaluationStatus.FAILED:
            return ToolErrorCode.EXECUTION_ERROR
        if evidence.action is not PolicyAction.ALLOW:
            return ToolErrorCode.POLICY_DENIED
        return None

    result = gateway._execute_idempotent(call, key=key, before_dispatch=check)
    return ProtectedRefundExecution(result, evidence)
