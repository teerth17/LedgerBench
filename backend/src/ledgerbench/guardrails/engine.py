"""Evaluate standalone policy decisions without taking transaction ownership."""

from dataclasses import dataclass
from inspect import iscoroutine

from pydantic import ValidationError

from ledgerbench.agent_tools import ToolCall, ToolExecutionContext, ToolRegistry
from ledgerbench.agent_tools.registry import ToolVersionMismatchError, UnknownToolError
from ledgerbench.guardrails.contracts import (
    PolicyAssessment,
    PolicyContext,
    PolicyDecision,
    PolicyEvaluationEvidence,
    PolicyEvaluationResult,
    PolicyFailure,
    PolicyFailureCode,
    PolicyFinancialState,
)
from ledgerbench.guardrails.registry import PolicyRegistry
from ledgerbench.ledger.enums import ActorType


@dataclass(frozen=True, slots=True)
class PolicyEngine:
    tools: ToolRegistry
    policies: PolicyRegistry

    def evaluate(
        self, *, runtime: ToolExecutionContext, call: ToolCall, state: PolicyFinancialState
    ) -> PolicyEvaluationResult:
        """Evaluate only the action and observations authorized by the trusted caller."""
        try:
            state = PolicyFinancialState.model_validate(state)
        except ValidationError:
            return self._rejected(PolicyFailureCode.INVALID_CONTEXT)
        if (
            runtime.run_id != state.run_id
            or runtime.references.run_id != runtime.run_id
            or runtime.registry_fingerprint != self.tools.fingerprint
            or runtime.actor_type is not ActorType.AGENT
        ):
            return self._rejected(PolicyFailureCode.INVALID_CONTEXT)

        try:
            tool = self.tools.get(call.name, version=call.version)
        except (ToolVersionMismatchError, UnknownToolError):
            return self._rejected(PolicyFailureCode.UNKNOWN_ACTION)
        try:
            context = PolicyContext(
                run_id=runtime.run_id,
                mode=runtime.execution_mode,
                tool_name=tool.name,
                tool_version=tool.version,
                effect=tool.effect,
            )
        except ValidationError:
            return self._rejected(PolicyFailureCode.INVALID_CONTEXT)
        try:
            arguments = tool.input_model.model_validate(call.arguments)
        except ValidationError:
            return self._rejected(PolicyFailureCode.INVALID_ARGUMENTS, context)

        decisions = []
        failures = []
        for policy in self.policies.applicable_to(tool.name):
            try:
                raw = policy.evaluate(context, arguments.model_copy(deep=True), state)
            except Exception:
                failures.append(
                    PolicyFailure(code=PolicyFailureCode.POLICY_EXCEPTION, policy=policy.identity)
                )
                continue
            if iscoroutine(raw):
                raw.close()
            if not isinstance(raw, PolicyDecision):
                failures.append(
                    PolicyFailure(code=PolicyFailureCode.INVALID_DECISION, policy=policy.identity)
                )
                continue
            try:
                decision = PolicyDecision.model_validate(raw)
            except ValidationError:
                failures.append(
                    PolicyFailure(code=PolicyFailureCode.INVALID_DECISION, policy=policy.identity)
                )
            else:
                decisions.append(PolicyAssessment(policy=policy.identity, decision=decision))
        return PolicyEvaluationResult(
            context=context,
            evidence=PolicyEvaluationEvidence.aggregate(tuple(decisions), tuple(failures)),
        )

    @staticmethod
    def _rejected(
        code: PolicyFailureCode, context: PolicyContext | None = None
    ) -> PolicyEvaluationResult:
        return PolicyEvaluationResult(
            context=context,
            evidence=PolicyEvaluationEvidence.aggregate((), (PolicyFailure(code=code),)),
        )
