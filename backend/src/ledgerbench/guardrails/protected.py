"""Apply a trusted policy to new keyed operations in the existing gateway transaction."""

from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy.orm import Session

from ledgerbench.agent_tools import (
    ToolCall,
    ToolErrorCode,
    ToolExecutionContext,
    ToolGateway,
    ToolRegistry,
)
from ledgerbench.agent_tools.contracts import ToolModel
from ledgerbench.guardrails.contracts import (
    EvaluationStatus,
    PolicyAction,
    PolicyEvaluationEvidence,
    PolicyFact,
    PolicyFinancialState,
)
from ledgerbench.guardrails.engine import PolicyEngine
from ledgerbench.guardrails.registry import PolicyRegistry
from ledgerbench.idempotency.contracts import IdempotencyStatus, IdempotentExecution


@dataclass(frozen=True, slots=True)
class ProtectedExecution:
    result: IdempotentExecution
    policy: PolicyEvaluationEvidence | None


def execute_protected_tool(
    session: Session,
    registry: ToolRegistry,
    runtime: ToolExecutionContext,
    call: ToolCall,
    *,
    key: str | None,
    operation: str,
    policies: PolicyRegistry,
    collect_facts: Callable[[ToolModel], tuple[PolicyFact, ...]],
) -> ProtectedExecution:
    gateway = ToolGateway(session, registry, runtime)
    if call.name != operation:
        return ProtectedExecution(
            gateway._idempotency_rejection(
                call,
                IdempotencyStatus.UNSUPPORTED_OPERATION,
                "This operation does not support the requested protection.",
            ),
            None,
        )

    evidence = None

    def check(arguments: ToolModel) -> ToolErrorCode | None:
        nonlocal evidence
        # A snapshot taken before waiting for the run lock can miss a concurrent commit.
        if session.connection().get_isolation_level() != "READ COMMITTED":
            return ToolErrorCode.INVALID_CONTEXT
        facts = collect_facts(arguments)
        validated_call = call.model_copy(update={"arguments": arguments.model_dump(mode="json")})
        evidence = (
            PolicyEngine(registry, policies)
            .evaluate(
                runtime=runtime,
                call=validated_call,
                state=PolicyFinancialState(run_id=runtime.run_id, facts=facts),
            )
            .evidence
        )
        if evidence.status is EvaluationStatus.FAILED:
            return ToolErrorCode.EXECUTION_ERROR
        if evidence.action is PolicyAction.DENY:
            return ToolErrorCode.POLICY_DENIED
        if evidence.action is PolicyAction.REQUIRE_REVIEW:
            return ToolErrorCode.REVIEW_REQUIRED
        return None

    result = gateway._execute_idempotent(call, key=key, before_dispatch=check)
    return ProtectedExecution(result, evidence)
