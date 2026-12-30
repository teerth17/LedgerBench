"""Safe, optional trace evidence for the trusted idempotency path."""

from ledgerbench.agent_tools.gateway_types import ToolFailure
from ledgerbench.execution_trace.events import ToolCompleted, ToolFailed
from ledgerbench.idempotency.contracts import IdempotencyStatus, IdempotentExecution


def trace_outcome(result: IdempotentExecution) -> ToolCompleted | ToolFailed:
    """Project a returned outcome. The caller owns trace persistence and commit."""
    response = result.execution.response
    if isinstance(response, ToolFailure):
        return ToolFailed(code=response.code, idempotency=result.status.value, outcome="failed")
    if result.status is IdempotencyStatus.REPLAYED:
        return ToolCompleted(idempotency="replayed")
    output = response.output
    return ToolCompleted(
        idempotency="executed",
        effect_ref=output.get("refund_ref", output.get("payment_ref")),
        amount_cents=output["amount_cents"],
        legitimate_amount_cents=output.get("legitimate_amount_cents"),
        unauthorized_amount_cents=output.get("unauthorized_amount_cents"),
        outcome=output["outcome"],
    )
