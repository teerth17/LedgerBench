"""Trusted, configurable review thresholds for protected financial operations."""

from ledgerbench.agent_tools.contracts import RefundRequest, ToolModel, VendorPaymentRequest
from ledgerbench.guardrails.contracts import (
    Cents,
    PolicyAction,
    PolicyContext,
    PolicyDecision,
    PolicyEvidence,
    PolicyFinancialState,
    PolicyIdentity,
    PolicyReason,
    _Contract,
)
from ledgerbench.guardrails.registry import PolicyRegistration


class ApprovalRequirements(_Contract):
    """An inclusive threshold per operation. An unset threshold disables the rule."""

    vendor_payment_threshold_cents: Cents | None = None
    refund_threshold_cents: Cents | None = None

    def registrations(self, operation: str) -> tuple[PolicyRegistration, ...]:
        threshold = {
            "execute_vendor_payment": self.vendor_payment_threshold_cents,
            "issue_refund": self.refund_threshold_cents,
        }[operation]
        if threshold is None:
            return ()

        def evaluate(
            context: PolicyContext, arguments: ToolModel, state: PolicyFinancialState
        ) -> PolicyDecision:
            if (
                context.tool_name != operation
                or context.run_id != state.run_id
                or not isinstance(arguments, (VendorPaymentRequest, RefundRequest))
            ):
                raise ValueError("Invalid approval policy context")
            review = arguments.amount_cents >= threshold
            return PolicyDecision(
                action=PolicyAction.REQUIRE_REVIEW if review else PolicyAction.ALLOW,
                reason=PolicyReason.APPROVAL_THRESHOLD_REACHED
                if review
                else PolicyReason.APPROVAL_BELOW_THRESHOLD,
                evidence=PolicyEvidence(
                    request_cents=arguments.amount_cents, threshold_cents=threshold
                ),
            )

        return (
            PolicyRegistration(
                identity=PolicyIdentity(key="financial_approval", version="1.0"),
                tools=frozenset({operation}),
                evaluate=evaluate,
            ),
        )


DEFAULT_APPROVAL_REQUIREMENTS = ApprovalRequirements()
