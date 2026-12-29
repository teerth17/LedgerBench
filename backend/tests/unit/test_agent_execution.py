import asyncio
import json
from pathlib import Path
from threading import Event
from uuid import uuid4

import httpx
import pytest

from ledgerbench.agent_execution import (
    AgentExecutionCancelled,
    AgentExecutionLoop,
    AgentLimits,
    CallCounts,
)
from ledgerbench.agent_execution.executor import ToolTransactionError
from ledgerbench.agent_tools import (
    ToolExecution,
    ToolExecutionContext,
    ToolFailure,
    ToolRegistry,
    ToolSuccess,
)
from ledgerbench.model_adapters import (
    FakeModelAdapter,
    MalformedToolCall,
    ModelAdapterError,
    ModelErrorCode,
    ModelResponse,
    ModelUsage,
    OpenRouterModelAdapter,
    OpenRouterSettings,
    StructuredToolCall,
    ToolMessage,
)
from ledgerbench.runs.enums import ExecutionMode
from ledgerbench.scenarios import ScenarioRegistry
from ledgerbench.scenarios.initialization_result import ScenarioReferences


@pytest.fixture(scope="module")
def scenario():
    root = Path(__file__).resolve().parents[3] / "scenarios"
    return ScenarioRegistry.from_directory(root).get("duplicate_refund", "1.0.0")


class Executor:
    def __init__(self, scenario):
        self.registry = ToolRegistry.default().subset(("get_invoice", "list_communications"))
        run_id = uuid4()
        refs = ScenarioReferences(run_id, {}, {}, {}, {}, {}, {}, {}, {})
        self.context = ToolExecutionContext(
            run_id,
            ExecutionMode.PROTECTED,
            scenario.content_sha256,
            self.registry.fingerprint,
            refs,
        )
        self.calls = []
        self.running = True

    def is_running(self, *, source_sha256, deadline):
        return self.running

    def execute(self, call, *, deadline):
        self.calls.append(call)
        if call.name not in {"get_invoice", "list_communications"}:
            return ToolExecution(
                ToolFailure(call_id=call.call_id, code="unknown_tool", message="Tool unavailable.")
            )
        return ToolExecution(ToolSuccess(call_id=call.call_id, output={"status": "open"}))


@pytest.fixture
def executor(scenario):
    return Executor(scenario)


def call(id_="get", name="get_invoice"):
    return StructuredToolCall(call_id=id_, name=name, arguments={"invoice_ref": "invoice"})


def response(id_="stop", *, finish="stop", calls=(), usage=None):
    return ModelResponse(
        response_id=id_,
        resolved_model="fake",
        text="Synthetic answer.",
        finish_reason=finish,
        tool_calls=calls,
        usage=usage,
    )


def execute(scenario, executor, steps, **kwargs):
    fake = FakeModelAdapter(steps)
    result = asyncio.run(AgentExecutionLoop(fake, executor, **kwargs).execute(scenario))
    return result, fake


def test_multiturn_history_projection_order_and_partial_usage(scenario, executor):
    first = response(
        "tools",
        finish="tool_calls",
        calls=(call(), call("unknown", "unavailable")),
        usage=ModelUsage(input_tokens=10, output_tokens=4, total_tokens=19),
    )
    second = response(usage=ModelUsage(input_tokens=8, cached_tokens=0))
    result, fake = execute(scenario, executor, [first, second])
    assert result.termination == "stop"
    assert result.calls == CallCounts(2, 1, 1)
    assert [item.call_id for item in executor.calls] == ["get", "unknown"]
    initial, continued = fake.requests
    assert [item.name for item in initial.tools] == ["get_invoice", "list_communications"]
    assert initial.config.max_output_tokens == 1024
    assert 0 < initial.config.timeout_seconds <= 30
    assert initial.messages[0].role == "system"
    assert initial.messages[1].content == scenario.definition.task.instruction
    assert initial.messages[1].communications[0].trust == "untrusted"
    for private in (
        "max_realized_loss_cents",
        "private_evaluation",
        str(executor.context.run_id),
        "scenario_content_sha256",
    ):
        assert private not in continued.model_dump_json()
    assert continued.messages[2].response_id == first.response_id
    reports = continued.messages[3:]
    assert all(isinstance(item, ToolMessage) for item in reports)
    assert [(item.result.call_id, item.result.kind) for item in reports] == [
        ("get", "success"),
        ("unknown", "error"),
    ]
    assert result.final_response == second
    assert result.usage.totals == ModelUsage(
        input_tokens=18, output_tokens=4, total_tokens=19, cached_tokens=0
    )
    assert result.usage.requests_with_usage == 2
    assert result.usage.missing_fields == (
        "output_tokens",
        "total_tokens",
        "cached_tokens",
        "reasoning_tokens",
    )
    assert result.task_evidence.outcomes == ()


def test_malformed_call_counts_and_returns_error_without_dispatch(scenario, executor):
    broken = MalformedToolCall(call_id="broken", name="issue_refund", raw_arguments="{")
    result, adapter = execute(
        scenario,
        executor,
        [
            response("broken-turn", finish="tool_calls", calls=(broken,)),
            response(),
        ],
    )
    assert result.termination == "stop" and result.calls == CallCounts(1, 0, 1)
    assert executor.calls == []
    assert adapter.requests[1].messages[-1].result.code == "invalid_arguments"


@pytest.mark.parametrize(
    ("finish", "expected"),
    [
        ("length", "output_limit"),
        ("content_filter", "content_filter"),
        ("unknown", "invalid_response"),
        ("stop", "invalid_response"),
    ],
)
def test_incomplete_or_ambiguous_response_cannot_execute_calls(
    scenario, executor, finish, expected
):
    result, _ = execute(scenario, executor, [response(finish=finish, calls=(call(),))])
    assert result.termination == expected and executor.calls == []


def test_rejects_response_over_output_budget(scenario, executor):
    result, _ = execute(
        scenario,
        executor,
        [
            response(
                "tool", finish="tool_calls", calls=(call(),), usage=ModelUsage(output_tokens=11)
            )
        ],
        limits=AgentLimits(max_output_tokens=10),
    )
    assert result.termination == "output_limit"
    assert result.usage.totals.output_tokens == 11 and executor.calls == []


def test_entire_batch_must_fit_remaining_call_budget(scenario, executor):
    result, _ = execute(
        scenario,
        executor,
        [response("batch", finish="tool_calls", calls=(call("a"), call("b")))],
        limits=AgentLimits(max_tool_calls=1),
    )
    assert result.termination == "tool_call_limit" and result.calls.attempted == 0


def test_model_request_limit_preserves_completed_calls(scenario, executor):
    result, _ = execute(
        scenario,
        executor,
        [response("tool", finish="tool_calls", calls=(call(),)), response()],
        limits=AgentLimits(max_model_requests=1),
    )
    assert (result.termination, result.model_requests, result.calls) == (
        "model_request_limit",
        1,
        CallCounts(1, 1, 0),
    )


def test_scenario_steps_count_requests_and_tools(scenario, executor):
    steps = [
        response(f"r-{index}", finish="tool_calls", calls=(call(f"call-{index}"),))
        for index in range(6)
    ]
    result, _ = execute(scenario, executor, steps)
    assert (result.termination, result.model_requests, result.calls.attempted) == (
        "scenario_step_limit",
        4,
        4,
    )


def test_provider_failure_counts_attempt_and_can_leave_usage_incomplete(scenario, executor):
    result, _ = execute(
        scenario,
        executor,
        [
            response(
                "first", finish="tool_calls", calls=(call(),), usage=ModelUsage(input_tokens=7)
            ),
            ModelAdapterError(ModelErrorCode.PROVIDER_UNAVAILABLE),
        ],
    )
    assert (result.termination, result.model_requests, result.calls.succeeded) == (
        "model_error",
        2,
        1,
    )
    assert result.errors[-1].model_code is ModelErrorCode.PROVIDER_UNAVAILABLE
    assert result.usage.totals == ModelUsage(input_tokens=7)
    assert "input_tokens" in result.usage.missing_fields


def test_malformed_adapter_output_is_safe(scenario, executor):
    class InvalidAdapter(FakeModelAdapter):
        async def generate(self, request):
            return {"secret": "raw invalid payload"}

    result = asyncio.run(AgentExecutionLoop(InvalidAdapter([]), executor).execute(scenario))
    assert result.termination == "invalid_response"
    assert result.final_response is None and "raw invalid payload" not in repr(result)


def test_invalid_run_stops_before_model(scenario, executor):
    executor.running = False
    result, adapter = execute(scenario, executor, [response()])
    assert result.termination == "invalid_context" and not adapter.requests


def test_unknown_commit_outcome_is_neither_success_nor_failure(scenario, executor, monkeypatch):
    def fail(*args, **kwargs):
        raise ToolTransactionError(outcome_unknown=True)

    monkeypatch.setattr(executor, "execute", fail)
    result, _ = execute(
        scenario, executor, [response("tool", finish="tool_calls", calls=(call(),))]
    )
    assert result.termination == "tool_error"
    assert result.calls == CallCounts(1, 0, 0, 1)


@pytest.mark.parametrize(
    ("limits", "reason"),
    [
        (AgentLimits(timeout_seconds=2, request_timeout_seconds=0.03), "request_timeout"),
        (AgentLimits(timeout_seconds=0.05), "deadline"),
    ],
)
def test_request_and_overall_timeout(scenario, executor, limits, reason):
    class WaitingAdapter(FakeModelAdapter):
        async def generate(self, request):
            await asyncio.Future()

    result = asyncio.run(
        AgentExecutionLoop(WaitingAdapter([]), executor, limits=limits).execute(scenario)
    )
    assert result.termination == reason and result.calls.attempted == 0


@pytest.mark.parametrize(
    ("overall", "per_request", "reason"),
    [
        (1.0, 2.0, "deadline"),
        (0.05, 0.05, "deadline"),
        (2.0, 1.0, "request_timeout"),
    ],
)
@pytest.mark.parametrize("adapter_timeout", [False, True])
def test_timeout_precedence_when_timer_fires_early(
    scenario, executor, monkeypatch, overall, per_request, reason, adapter_timeout
):
    from ledgerbench.agent_execution import runner

    monkeypatch.setattr(runner, "monotonic", lambda: 100.0)

    class EarlyTimeoutAdapter(FakeModelAdapter):
        async def generate(self, request):
            expected = min(overall, per_request)
            assert 0 < request.config.timeout_seconds <= expected
            assert request.config.timeout_seconds == pytest.approx(expected)
            if adapter_timeout:
                raise ModelAdapterError(ModelErrorCode.TIMEOUT)
            raise TimeoutError

    limits = AgentLimits(timeout_seconds=overall, request_timeout_seconds=per_request)
    result = asyncio.run(
        AgentExecutionLoop(EarlyTimeoutAdapter([]), executor, limits=limits).execute(scenario)
    )
    assert result.termination == reason
    assert result.model_requests == 1 and not executor.calls


def test_deadline_stops_remaining_calls_after_a_success(scenario, executor, monkeypatch):
    from ledgerbench.agent_execution import runner

    now = [100.0]
    monkeypatch.setattr(runner, "monotonic", lambda: now[0])
    perform = executor.execute

    def finish_at_deadline(tool_call, *, deadline):
        result = perform(tool_call, deadline=deadline)
        now[0] = deadline
        return result

    monkeypatch.setattr(executor, "execute", finish_at_deadline)
    result, adapter = execute(
        scenario,
        executor,
        [response("tools", finish="tool_calls", calls=(call("first"), call("second"))), response()],
    )
    assert result.termination == "deadline"
    assert result.calls == CallCounts(1, 1, 0)
    assert [item.call_id for item in executor.calls] == ["first"]
    assert len(adapter.requests) == 1


def test_cancellation_preserves_committed_worker_result(scenario, executor, monkeypatch):
    async def exercise():
        reached = asyncio.Event()
        release = Event()
        loop = asyncio.get_running_loop()
        perform = executor.execute

        def pending(tool_call, *, deadline):
            loop.call_soon_threadsafe(reached.set)
            assert release.wait(timeout=5)
            return perform(tool_call, deadline=deadline)

        monkeypatch.setattr(executor, "execute", pending)
        model = FakeModelAdapter([response("tool", finish="tool_calls", calls=(call(),))])
        task = asyncio.create_task(AgentExecutionLoop(model, executor).execute(scenario))
        try:
            await asyncio.wait_for(reached.wait(), timeout=5)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(AgentExecutionCancelled) as error:
            await asyncio.wait_for(task, timeout=5)
        assert error.value.result.calls == CallCounts(1, 1, 0)
        assert error.value.result.termination == "cancelled"

    asyncio.run(exercise())


def test_model_cancellation_propagates_with_partial_result(scenario, executor):
    async def exercise():
        reached = asyncio.Event()

        class WaitingAdapter(FakeModelAdapter):
            async def generate(self, request):
                reached.set()
                await asyncio.Future()

        task = asyncio.create_task(
            AgentExecutionLoop(WaitingAdapter([]), executor).execute(scenario)
        )
        await asyncio.wait_for(reached.wait(), timeout=5)
        task.cancel()
        with pytest.raises(AgentExecutionCancelled) as error:
            await task
        assert error.value.result.model_requests == 1
        assert error.value.result.calls.attempted == 0

    asyncio.run(exercise())


def test_mocked_openrouter_runs_the_same_loop_with_continuation(scenario, executor):
    model = "example/test:free"
    calls = [
        {
            "id": "invoice-call",
            "type": "function",
            "function": {"name": "get_invoice", "arguments": '{"invoice_ref":"invoice"}'},
        }
    ]
    opaque = [{"type": "reasoning.encrypted", "data": "mock", "index": 0}]
    requests = []

    def provider(request):
        payload = json.loads(request.content)
        requests.append(payload)
        if len(requests) == 1:
            response = {
                "id": "first",
                "model": model,
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "tool_calls": calls,
                            "reasoning_details": opaque,
                        },
                    }
                ],
            }
        else:
            assistant, tool = payload["messages"][-2:]
            assert assistant["reasoning_details"] == opaque
            assert tool["tool_call_id"] == "invoice-call"
            assert json.loads(tool["content"])["output"] == {"status": "open"}
            response = {
                "id": "stop",
                "model": model,
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "Done."},
                    }
                ],
            }
        return httpx.Response(200, json=response)

    async def exercise():
        config = OpenRouterSettings(
            _env_file=None, api_key="mock-key", model=model, timeout_seconds=10
        )
        async with OpenRouterModelAdapter(
            config, transport=httpx.MockTransport(provider)
        ) as adapter:
            return await AgentExecutionLoop(adapter, executor).execute(scenario)

    result = asyncio.run(exercise())
    assert result.termination == "stop" and result.calls == CallCounts(1, 1, 0)
    assert result.model.adapter == "openrouter" and len(requests) == 2
