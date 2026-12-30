from dataclasses import FrozenInstanceError, replace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ledgerbench.agent_tools import ToolCall, ToolExecutionContext, ToolRegistry
from ledgerbench.agent_tools.contracts import RefundRequest
from ledgerbench.execution_trace.events import MAX_PAYLOAD_BYTES
from ledgerbench.guardrails import (
    EvaluationReason,
    EvaluationStatus,
    PolicyAction,
    PolicyDecision,
    PolicyEngine,
    PolicyEvaluationEvidence,
    PolicyEvidence,
    PolicyFact,
    PolicyFailureCode,
    PolicyFinancialState,
    PolicyIdentity,
    PolicyRegistration,
    PolicyRegistry,
)
from ledgerbench.runs.enums import ExecutionMode
from ledgerbench.scenarios.initialization_result import ScenarioReferences
from ledgerbench.simulator.refunds.schemas import RefundTotals


@pytest.fixture
def invocation():
    tools = ToolRegistry.default()
    run_id = uuid4()
    references = ScenarioReferences(run_id, {}, {}, {}, {}, {}, {}, {}, {})
    runtime = ToolExecutionContext(
        run_id,
        ExecutionMode.PROTECTED,
        "a" * 64,
        tools.fingerprint,
        references,
    )
    call = ToolCall(
        call_id="call-1",
        name="issue_refund",
        arguments={"payment_ref": "original", "amount_cents": 100, "reason": "Synthetic request"},
    )
    return tools, runtime, call, PolicyFinancialState(run_id=run_id)


def register(key, callback, *, version="1.0", tools=("issue_refund",)):
    return PolicyRegistration(
        identity=PolicyIdentity(key=key, version=version),
        tools=tools,
        evaluate=callback,
    )


def allow(*args):
    return PolicyDecision(action="allow", reason="condition_met")


def evaluate(invocation, *registrations):
    tools, runtime, call, state = invocation
    return PolicyEngine(tools, PolicyRegistry(registrations)).evaluate(
        runtime=runtime,
        call=call,
        state=state,
    )


@pytest.mark.parametrize(
    ("actions", "expected"),
    [
        (["allow", "allow"], "allow"),
        (["require_review", "allow"], "require_review"),
        (["deny", "allow", "require_review"], "deny"),
    ],
)
def test_precedence_order_and_individual_decisions(invocation, actions, expected):
    seen = []

    def registration(key, action):
        def policy(context, arguments, state):
            assert context.run_id == state.run_id
            assert context.mode is ExecutionMode.PROTECTED
            assert context.tool_name == "issue_refund" and context.tool_version == "1.0"
            assert context.effect == "financial_mutation"
            assert isinstance(arguments, RefundRequest) and arguments.amount_cents == 100
            seen.append(key)
            return PolicyDecision(action=action, reason="condition_met")

        return register(key, policy)

    entries = [registration(f"policy_{index}", action) for index, action in enumerate(actions)]
    result = evaluate(invocation, *reversed(entries))
    assert result.evidence.action == expected
    assert result.evidence.status is EvaluationStatus.EVALUATED
    assert result.evidence.reason is EvaluationReason.POLICY_DECISIONS
    assert seen == [entry.identity.key for entry in entries]
    assert [item.decision.action for item in result.evidence.decisions] == actions
    assert result.evidence.failures == ()


@pytest.mark.parametrize("nonempty", [False, True])
def test_no_applicable_policy_allows_explicitly(invocation, nonempty):
    def must_not_run(*args):
        pytest.fail("Non-applicable policy was evaluated")

    entries = (
        [register("different_tool", must_not_run, tools=("execute_vendor_payment",))]
        if nonempty
        else []
    )
    result = evaluate(invocation, *entries)
    assert result.evidence.status == "evaluated"
    assert result.evidence.action is PolicyAction.ALLOW
    assert result.evidence.reason is EvaluationReason.NO_APPLICABLE_POLICY
    assert result.evidence.decisions == result.evidence.failures == ()


def test_registry_rejects_duplicates_and_snapshots_collections():
    actions = {"issue_refund"}
    entry = register("test_rule", allow, tools=actions)
    entries = [entry]
    registry = PolicyRegistry(entries)
    entries.clear()
    actions.add("execute_vendor_payment")
    assert registry.applicable_to("issue_refund") == (entry,)
    assert not registry.applicable_to("execute_vendor_payment")
    with pytest.raises(FrozenInstanceError):
        registry._registrations = ()
    with pytest.raises(ValidationError):
        entry.tools = frozenset()
    with pytest.raises(ValueError, match="Duplicate"):
        PolicyRegistry([entry, register("test_rule", allow, version="2.0")])


def test_registry_rejects_async_evaluation():
    async def policy(*args):
        return allow()

    with pytest.raises(ValueError, match="synchronous"):
        PolicyRegistry([register("async_rule", policy)])


@pytest.mark.parametrize(
    ("key", "version", "tools"),
    [
        ("Invalid Key", "1.0", ("issue_refund",)),
        ("test", "latest", ("issue_refund",)),
        ("test", "1.0", ("Issue Refund",)),
        ("test", "1.0", ()),
    ],
)
def test_registration_requires_stable_identity_and_explicit_actions(key, version, tools):
    with pytest.raises(ValidationError):
        register(key, allow, version=version, tools=tools)


@pytest.mark.parametrize(
    "overrides",
    [
        {"run_id": "forged"},
        {"mode": "unprotected"},
        {"policy": "some_policy"},
        {"amount_cents": True},
        {"amount_cents": -1},
    ],
)
def test_invalid_tool_arguments_never_reach_policy(invocation, overrides):
    tools, runtime, call, state = invocation
    call = call.model_copy(update={"arguments": {**call.arguments, **overrides}})
    result = evaluate((tools, runtime, call, state), register("assert_allow", allow))
    assert result.evidence.action is PolicyAction.DENY and result.evidence.status == "failed"
    assert result.evidence.failures[0].code is PolicyFailureCode.INVALID_ARGUMENTS
    assert not result.evidence.decisions


def test_resolution_uses_actual_registry_and_exact_requested_version(invocation):
    tools, runtime, call, state = invocation
    for bad_call in (
        call.model_copy(update={"version": "9.0"}),
        call.model_copy(update={"name": "private_key"}),
    ):
        result = evaluate((tools, runtime, bad_call, state), register("refund", allow))
        assert result.evidence.failures[0].code is PolicyFailureCode.UNKNOWN_ACTION
        assert result.context is None and "private_key" not in result.model_dump_json()
    subset = tools.subset(["get_invoice"])
    result = evaluate(
        (subset, replace(runtime, registry_fingerprint=subset.fingerprint), call, state)
    )
    assert result.evidence.failures[0].code is PolicyFailureCode.UNKNOWN_ACTION


def refund_totals(run_id):
    return RefundTotals(
        run_id=run_id,
        payment_id=uuid4(),
        refund_count=1,
        total_amount_cents=500,
        legitimate_amount_cents=500,
        unauthorized_amount_cents=0,
        remaining_refundable_cents=200,
    )


def test_materialized_state_and_context_are_read_only(invocation):
    tools, runtime, call, _ = invocation
    totals = refund_totals(runtime.run_id)
    supplied = [PolicyFact(reference="original", observation=totals)]
    state = PolicyFinancialState(run_id=runtime.run_id, facts=supplied)
    supplied.clear()

    def inspect(context, arguments, financial_state):
        (fact,) = financial_state.facts
        assert fact.reference == arguments.payment_ref
        assert fact.observation == totals
        with pytest.raises(ValidationError):
            context.mode = ExecutionMode.UNPROTECTED
        with pytest.raises(ValidationError):
            fact.observation.remaining_refundable_cents = 0
        with pytest.raises(ValidationError):
            financial_state.run_id = uuid4()
        return PolicyDecision(
            action="allow",
            reason="condition_met",
            evidence=PolicyEvidence(
                request_cents=arguments.amount_cents,
                observed_cents=totals.remaining_refundable_cents,
            ),
        )

    result = evaluate((tools, runtime, call, state), register("observe", inspect))
    assert result.evidence.decisions[0].decision.evidence.observed_cents == 200
    assert str(totals.payment_id) not in result.evidence.model_dump_json()
    assert "Synthetic request" not in result.evidence.model_dump_json()


def test_foreign_observation_context_and_catalog_are_rejected(invocation):
    tools, runtime, call, state = invocation
    other = uuid4()
    foreign = PolicyFact(reference="original", observation=refund_totals(other))
    with pytest.raises(ValidationError, match="another run"):
        PolicyFinancialState(run_id=runtime.run_id, facts=(foreign,))
    with pytest.raises(ValidationError, match="Duplicate"):
        PolicyFinancialState(run_id=other, facts=(foreign, foreign))

    cases = (
        (runtime, PolicyFinancialState(run_id=other, facts=(foreign,))),
        (runtime, PolicyFinancialState.model_construct(run_id=runtime.run_id, facts=(foreign,))),
        (replace(runtime, references=replace(runtime.references, run_id=other)), state),
        (replace(runtime, registry_fingerprint="f" * 64), state),
    )
    for context, observations in cases:
        result = evaluate((tools, context, call, observations), register("test", allow))
        assert result.evidence.failures[0].code is PolicyFailureCode.INVALID_CONTEXT
        assert result.context is None and not result.evidence.decisions


def test_policy_failure_is_fail_closed_and_distinct_from_policy_denial(invocation):
    def denies(*args):
        return PolicyDecision(action="deny", reason="condition_unmet")

    def fails(*args):
        raise RuntimeError("unredacted provider credentials")

    def malformed(*args):
        return PolicyDecision.model_construct(action="wrong", reason="sensitive")

    denial = evaluate(invocation, register("denial", denies))
    assert denial.evidence.action == "deny" and denial.evidence.status == "evaluated"
    assert denial.evidence.failures == ()
    result = evaluate(
        invocation,
        register("z_allow", allow),
        register("a_exception", fails),
        register("b_malformed", malformed),
        register("c_denial", denies),
    )
    assert result.evidence.action == "deny" and result.evidence.status == "failed"
    assert result.evidence.reason == "evaluation_failed"
    assert [row.policy.key for row in result.evidence.decisions] == ["c_denial", "z_allow"]
    assert [row.code for row in result.evidence.failures] == [
        "policy_exception",
        "invalid_decision",
    ]
    serialized = result.evidence.model_dump_json()
    assert "unredacted" not in serialized and "sensitive" not in serialized
    assert PolicyEvaluationEvidence.model_validate_json(serialized) == result.evidence


def test_explicit_evaluation_works_the_same_in_both_modes(invocation):
    tools, runtime, call, state = invocation
    registry = PolicyRegistry([register("test", allow)])
    engine = PolicyEngine(tools, registry)
    protected = engine.evaluate(runtime=runtime, call=call, state=state)
    unprotected = engine.evaluate(
        runtime=replace(runtime, execution_mode=ExecutionMode.UNPROTECTED),
        call=call,
        state=state,
    )
    assert unprotected.context.mode == "unprotected" and protected.context.mode == "protected"
    assert unprotected.evidence == protected.evidence


@pytest.mark.parametrize(
    "fields",
    [
        {"request_cents": -1},
        {"observed_cents": True},
        {"threshold_cents": 2**63},
        {"condition_met": "true"},
        {"message": "arbitrary policy text"},
    ],
)
def test_evidence_is_typed_and_bounded(fields):
    with pytest.raises(ValidationError):
        PolicyEvidence(**fields)


def test_maximum_registry_evidence_fits_existing_trace_budget(invocation):
    def policy(*args):
        return PolicyDecision(
            action="require_review",
            reason="requires_judgment",
            evidence=PolicyEvidence(
                request_cents=2**63 - 1,
                observed_cents=2**63 - 1,
                threshold_cents=2**63 - 1,
                condition_met=False,
            ),
        )

    entries = [
        register(f"{'a' * 46}{index:02}", policy, version="12345678.1234567") for index in range(32)
    ]
    result = evaluate(invocation, *entries)
    assert len(result.evidence.decisions) == 32
    assert len(result.evidence.model_dump_json().encode("utf-8")) < MAX_PAYLOAD_BYTES
    with pytest.raises(ValueError, match="size"):
        PolicyRegistry([*entries, register("extra", allow)])
