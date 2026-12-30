"""Safe, optional trace evidence for the trusted idempotency path."""

from ledgerbench.agent_tools.gateway_types import ToolFailure
from ledgerbench.execution_trace.events import ToolCompleted, ToolFailed
from ledgerbench.guardrails.contracts import (
    EvaluationStatus,
    PolicyAction,
    PolicyEvaluationEvidence,
)
from ledgerbench.idempotency.contracts import IdempotencyStatus, IdempotentExecution


def trace_outcome(
    result: IdempotentExecution, *, policy: PolicyEvaluationEvidence | None = None
) -> ToolCompleted | ToolFailed:
    """Project a returned outcome. The caller owns trace persistence and commit."""
    expected_action = {
        IdempotencyStatus.POLICY_DENIED: PolicyAction.DENY,
        IdempotencyStatus.REVIEW_REQUIRED: PolicyAction.REQUIRE_REVIEW,
    }.get(result.status)
    if expected_action is not None and (
        policy is None
        or policy.status is not EvaluationStatus.EVALUATED
        or policy.action is not expected_action
    ):
        raise ValueError("Policy rejection requires matching evaluated evidence")
    if policy is not None and (
        result.status is IdempotencyStatus.REPLAYED
        or (result.status is IdempotencyStatus.EXECUTED and policy.action is not PolicyAction.ALLOW)
    ):
        raise ValueError("Policy evidence does not match the execution outcome")
    response = result.execution.response
    if isinstance(response, ToolFailure):
        return ToolFailed(
            code=response.code, idempotency=result.status.value, outcome="failed", policy=policy
        )
    if result.status is IdempotencyStatus.REPLAYED:
        return ToolCompleted(idempotency="replayed")
    output = response.output
    return ToolCompleted(
        idempotency="executed",
        policy=policy,
        effect_ref=output.get("refund_ref", output.get("payment_ref")),
        amount_cents=output["amount_cents"],
        legitimate_amount_cents=output.get("legitimate_amount_cents"),
        unauthorized_amount_cents=output.get("unauthorized_amount_cents"),
        outcome=output["outcome"],
    )
