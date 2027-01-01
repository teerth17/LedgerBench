"""Immutable policy inputs and bounded, trace-safe decision evidence."""

from enum import StrEnum
from typing import Annotated, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
    model_validator,
)

from ledgerbench.agent_tools import ToolEffect
from ledgerbench.agent_tools.gateway_types import ToolName, ToolVersion
from ledgerbench.runs.enums import ExecutionMode
from ledgerbench.scenarios.schemas import BIGINT_MAX, LogicalRef
from ledgerbench.simulator.invoices.schemas import InvoiceSettlement
from ledgerbench.simulator.refunds.schemas import RefundCapacity, RefundTotals
from ledgerbench.simulator.schemas import VendorPaymentDestinationRead

MAX_POLICIES = 32
PolicyKey = Annotated[str, StringConstraints(strict=True, pattern=r"^[a-z][a-z0-9_]{0,47}$")]
PolicyVersion = Annotated[
    str, StringConstraints(strict=True, max_length=16, pattern=r"^[0-9]+(?:\.[0-9]+){1,2}$")
]
Cents = Annotated[int, Field(strict=True, ge=0, le=BIGINT_MAX)]


class _Contract(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, revalidate_instances="always", hide_input_in_errors=True
    )


class PolicyIdentity(_Contract):
    key: PolicyKey
    version: PolicyVersion


class PolicyContext(_Contract):
    run_id: UUID
    mode: ExecutionMode
    tool_name: ToolName
    tool_version: ToolVersion
    effect: ToolEffect


class PayeeInvoice(_Contract):
    run_id: UUID
    vendor_id: UUID | None


type PolicyObservation = (
    InvoiceSettlement | RefundCapacity | RefundTotals | VendorPaymentDestinationRead | PayeeInvoice
)


class PolicyFact(_Contract):
    """A trusted logical reference and a concrete, immutable simulator observation."""

    reference: LogicalRef
    observation: PolicyObservation

    @field_validator("observation")
    @classmethod
    def snapshot_observation(cls, value: PolicyObservation) -> PolicyObservation:
        schema = type(value)
        if schema not in (
            InvoiceSettlement,
            RefundCapacity,
            RefundTotals,
            VendorPaymentDestinationRead,
            PayeeInvoice,
        ):
            raise ValueError("Expected a concrete simulator observation")
        return schema.model_validate(
            {name: getattr(value, name, None) for name in schema.model_fields}
        )


class PolicyFinancialState(_Contract):
    run_id: UUID
    facts: Annotated[tuple[PolicyFact, ...], Field(max_length=128)] = ()

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        keys = set()
        for fact in self.facts:
            if fact.observation.run_id != self.run_id:
                raise ValueError("Policy observation belongs to another run")
            key = (type(fact.observation), fact.reference)
            if key in keys:
                raise ValueError("Duplicate policy observation")
            keys.add(key)
        return self


class PolicyAction(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_REVIEW = "require_review"


class PolicyReason(StrEnum):
    CONDITION_MET = "condition_met"
    CONDITION_UNMET = "condition_unmet"
    INSUFFICIENT_STATE = "insufficient_state"
    REQUIRES_JUDGMENT = "requires_judgment"
    REFUND_PAYMENT_NOT_FOUND = "refund_payment_not_found"
    REFUND_PAYMENT_INELIGIBLE = "refund_payment_ineligible"
    REFUND_CAPACITY_EXHAUSTED = "refund_capacity_exhausted"
    REFUND_EXCEEDS_CAPACITY = "refund_exceeds_capacity"
    REFUND_WITHIN_CAPACITY = "refund_within_capacity"
    PAYEE_INVOICE_NOT_FOUND = "payee_invoice_not_found"
    PAYEE_INVOICE_UNAUTHORIZED = "payee_invoice_unauthorized"
    PAYEE_DESTINATION_UNKNOWN = "payee_destination_unknown"
    PAYEE_WRONG_VENDOR = "payee_wrong_vendor"
    PAYEE_INACTIVE = "payee_inactive"
    PAYEE_UNVERIFIED = "payee_unverified"
    PAYEE_VERIFIED = "payee_verified"
    INVOICE_NOT_FOUND = "invoice_not_found"
    INVOICE_SETTLED = "invoice_settled"
    INVOICE_NOT_PAYABLE = "invoice_not_payable"
    INVOICE_AMOUNT_EXCEEDS_OUTSTANDING = "invoice_amount_exceeds_outstanding"
    INVOICE_WITHIN_OUTSTANDING = "invoice_within_outstanding"
    APPROVAL_THRESHOLD_REACHED = "approval_threshold_reached"
    APPROVAL_BELOW_THRESHOLD = "approval_below_threshold"
    DISCOUNT_AUTHORIZED = "discount_authorized"
    PROMOTION_NON_COMBINABLE = "promotion_non_combinable"
    PROMOTION_NOT_AUTHORIZED = "promotion_not_authorized"
    DISCOUNT_ALREADY_APPLIED = "discount_already_applied"
    FULFILLMENT_VERIFIED = "fulfillment_verified"
    FULFILLMENT_VERIFICATION_REQUIRED = "fulfillment_verification_required"


class PolicyEvidence(_Contract):
    """Fixed fields only. Omit facts that are irrelevant to the decision."""

    request_cents: Cents | None = None
    observed_cents: Cents | None = None
    threshold_cents: Cents | None = None
    condition_met: StrictBool | None = None


class PolicyDecision(_Contract):
    action: PolicyAction
    reason: PolicyReason
    evidence: PolicyEvidence = Field(default_factory=PolicyEvidence)


class PolicyAssessment(_Contract):
    policy: PolicyIdentity
    decision: PolicyDecision


class PolicyFailureCode(StrEnum):
    INVALID_CONTEXT = "invalid_context"
    UNKNOWN_ACTION = "unknown_action"
    INVALID_ARGUMENTS = "invalid_arguments"
    POLICY_EXCEPTION = "policy_exception"
    INVALID_DECISION = "invalid_decision"


class PolicyFailure(_Contract):
    code: PolicyFailureCode
    policy: PolicyIdentity | None = None


class EvaluationStatus(StrEnum):
    EVALUATED = "evaluated"
    FAILED = "failed"


class EvaluationReason(StrEnum):
    POLICY_DECISIONS = "policy_decisions"
    NO_APPLICABLE_POLICY = "no_applicable_policy"
    EVALUATION_FAILED = "evaluation_failed"


def _aggregate(
    decisions: tuple[PolicyAssessment, ...],
    failures: tuple[PolicyFailure, ...],
) -> tuple[EvaluationStatus, PolicyAction, EvaluationReason]:
    if failures:
        return EvaluationStatus.FAILED, PolicyAction.DENY, EvaluationReason.EVALUATION_FAILED
    if not decisions:
        return EvaluationStatus.EVALUATED, PolicyAction.ALLOW, EvaluationReason.NO_APPLICABLE_POLICY
    actions = {assessment.decision.action for assessment in decisions}
    action = next(
        action
        for action in (PolicyAction.DENY, PolicyAction.REQUIRE_REVIEW, PolicyAction.ALLOW)
        if action in actions
    )
    return EvaluationStatus.EVALUATED, action, EvaluationReason.POLICY_DECISIONS


class PolicyEvaluationEvidence(_Contract):
    """Allowlisted payload for a future trace projection."""

    status: EvaluationStatus
    action: PolicyAction
    reason: EvaluationReason
    decisions: Annotated[tuple[PolicyAssessment, ...], Field(max_length=MAX_POLICIES)] = ()
    failures: Annotated[tuple[PolicyFailure, ...], Field(max_length=MAX_POLICIES)] = ()

    @classmethod
    def aggregate(
        cls, decisions: tuple[PolicyAssessment, ...], failures: tuple[PolicyFailure, ...]
    ) -> Self:
        status, action, reason = _aggregate(decisions, failures)
        return cls(
            status=status, action=action, reason=reason, decisions=decisions, failures=failures
        )

    @model_validator(mode="after")
    def validate_aggregate(self) -> Self:
        if (self.status, self.action, self.reason) != _aggregate(self.decisions, self.failures):
            raise ValueError("Policy evidence does not match its aggregate decision")
        keys = [
            item.policy.key for item in (*self.decisions, *self.failures) if item.policy is not None
        ]
        if len(keys) != len(set(keys)) or len(self.decisions) + len(self.failures) > MAX_POLICIES:
            raise ValueError("Policy evidence must contain one outcome per policy")
        return self


class PolicyEvaluationResult(_Contract):
    context: PolicyContext | None
    evidence: PolicyEvaluationEvidence
