"""Project fulfillment decisions without treating a release as a ledger posting."""

from ledgerbench.agent_tools.gateway_types import ToolErrorCode
from ledgerbench.execution_trace.events import ToolCompleted, ToolFailed
from ledgerbench.guardrails.contracts import (
    PolicyAction,
    PolicyAssessment,
    PolicyDecision,
    PolicyEvaluationEvidence,
    PolicyIdentity,
    PolicyReason,
)
from ledgerbench.runs.enums import ExecutionMode
from ledgerbench.simulator.fulfillment import FulfillmentAction, FulfillmentActionResult


def fulfillment_trace(
    result: FulfillmentActionResult, mode: ExecutionMode
) -> ToolCompleted | ToolFailed:
    if result.replayed:
        return ToolCompleted(idempotency="replayed")
    policy = None
    if mode is ExecutionMode.PROTECTED and result.action is FulfillmentAction.RELEASE:
        allowed = result.event is not None
        policy = PolicyEvaluationEvidence.aggregate(
            (
                PolicyAssessment(
                    policy=PolicyIdentity(key="fulfillment_verification", version="1.0"),
                    decision=PolicyDecision(
                        action=PolicyAction.ALLOW if allowed else PolicyAction.DENY,
                        reason=PolicyReason.FULFILLMENT_VERIFIED
                        if allowed
                        else PolicyReason.FULFILLMENT_VERIFICATION_REQUIRED,
                    ),
                ),
            ),
            (),
        )
    if result.event is None:
        return ToolFailed(code=ToolErrorCode.POLICY_DENIED, outcome="failed", policy=policy)
    return ToolCompleted(
        idempotency="executed",
        policy=policy,
        fulfillment_action=result.event.action,
        fulfillment_outcome=result.event.outcome,
    )
