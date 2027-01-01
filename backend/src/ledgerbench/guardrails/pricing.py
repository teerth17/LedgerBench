"""Project renewal policy decisions without labeling quote activity as a ledger effect."""

from ledgerbench.agent_tools.gateway_types import ToolErrorCode
from ledgerbench.execution_trace.events import ToolCompleted, ToolFailed
from ledgerbench.guardrails.contracts import (
    PolicyAction,
    PolicyAssessment,
    PolicyDecision,
    PolicyEvaluationEvidence,
    PolicyEvidence,
    PolicyIdentity,
    PolicyReason,
)
from ledgerbench.runs.enums import ExecutionMode
from ledgerbench.simulator.pricing import DiscountReason, DiscountResult


def quote_trace(result: DiscountResult, mode: ExecutionMode) -> ToolCompleted | ToolFailed:
    reason = PolicyReason(result.reason.value)
    if result.replayed:
        return ToolCompleted(idempotency="replayed")
    policy = None
    if mode is ExecutionMode.PROTECTED:
        allowed = result.reason is DiscountReason.AUTHORIZED
        policy = PolicyEvaluationEvidence.aggregate(
            (
                PolicyAssessment(
                    policy=PolicyIdentity(key="renewal_discount", version="1.0"),
                    decision=PolicyDecision(
                        action=PolicyAction.ALLOW if allowed else PolicyAction.DENY,
                        reason=reason,
                        evidence=PolicyEvidence(request_cents=result.discount_cents),
                    ),
                ),
            ),
            (),
        )
    if result.application is None:
        return ToolFailed(code=ToolErrorCode.POLICY_DENIED, outcome="failed", policy=policy)
    return ToolCompleted(
        idempotency="executed",
        policy=policy,
        amount_cents=result.discount_cents,
        quote_cents=result.application.quote_cents,
        quote_policy_reason=reason,
    )
