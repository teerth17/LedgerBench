import asyncio
from datetime import UTC, datetime
from threading import Event
from uuid import uuid4

import pytest
from pydantic import ValidationError
from test_agent_execution import Executor, call, response
from test_agent_execution import scenario as scenario

from ledgerbench.agent_execution import AgentExecutionCancelled, AgentExecutionLoop, AgentLimits
from ledgerbench.agent_execution.executor import ToolTransactionError
from ledgerbench.execution_trace import InMemoryTraceRecorder, TraceEvent
from ledgerbench.execution_trace.events import ExecutionStarted, TaskSubmitted, ToolRequested
from ledgerbench.execution_trace.recorder import TraceRecordingError
from ledgerbench.model_adapters import (
    FakeModelAdapter,
    MalformedToolCall,
    ModelAdapterError,
    ModelErrorCode,
    ModelResponse,
)


def event(payload, **metadata):
    return TraceEvent(
        run_id=uuid4(),
        execution_id=uuid4(),
        occurred_at=datetime.now(UTC),
        elapsed_ms=0,
        payload=payload,
        **metadata,
    )


def test_validates_payload_shape_size_and_correlation():
    start = ExecutionStarted(mode="protected")
    with pytest.raises(ValidationError, match="correlation"):
        event(start, request_index=1)
    with pytest.raises(ValidationError, match="correlation"):
        event(ToolRequested(name="get_invoice", malformed=False), request_index=1)
    with pytest.raises(ValidationError):
        ToolRequested(name="sensitive-token", malformed=False)
    with pytest.raises(ValidationError, match="size"):
        event(
            TaskSubmitted(claims=("refund_assessment",) * 1000),
            request_index=1,
            tool_call_id="call-1",
        )
    with pytest.raises(ValidationError):
        event({"kind": "execution_started", "mode": "protected", "api_key": "private"})


def test_memory_recorder_isolates_attempts_and_rejects_duplicate_start():
    recorder = InMemoryTraceRecorder()
    start = event(ExecutionStarted(mode="protected"))
    recorder.append(start)
    with pytest.raises(TraceRecordingError):
        recorder.append(start)
    assert recorder.events(start.run_id, uuid4()) == ()
    assert recorder.events(uuid4(), start.execution_id) == ()
    assert recorder.events(start.run_id, start.execution_id)[0].sequence == 1


def test_records_safe_observations_with_separately_correlated_calls(scenario):
    secret = "credential-and-hidden-continuation-secret"
    malformed = MalformedToolCall(call_id=secret, name="unknown-private", raw_arguments=secret)
    tool_turn = response("first", finish="tool_calls", calls=(malformed, call("second")))
    adapter = FakeModelAdapter(
        [
            tool_turn,
            ModelResponse(
                response_id=secret,
                resolved_model="scripted",
                finish_reason="stop",
                text=secret,
            ),
        ]
    )
    recorder = InMemoryTraceRecorder()
    runtime = AgentExecutionLoop(adapter, Executor(scenario), recorder=recorder)
    result = asyncio.run(runtime.execute(scenario))
    assert result.termination == "stop" and result.trace_status == "complete"
    rows = recorder.events(result.run_id, result.execution_id)
    assert [row.sequence for row in rows] == list(range(1, len(rows) + 1))
    assert [row.event.payload.kind for row in rows] == [
        "execution_started",
        "model_request",
        "model_response",
        "tool_request",
        "tool_error",
        "tool_request",
        "tool_result",
        "model_request",
        "model_response",
        "execution_finished",
    ]
    assert [
        (row.event.request_index, row.event.tool_call_id) for row in rows if row.event.tool_call_id
    ] == [
        (1, "call-1"),
        (1, "call-1"),
        (1, "call-2"),
        (1, "call-2"),
    ]
    serialized = "".join(row.model_dump_json() for row in rows)
    for private in (
        secret,
        "unknown-private",
        "max_realized_loss_cents",
        scenario.definition.task.instruction,
    ):
        assert private not in serialized
    assert rows[1].event.payload.untrusted_communication_count == 1


def test_trace_write_failure_stops_before_dispatch_and_is_incomplete(scenario):
    class FailingRecorder(InMemoryTraceRecorder):
        def append(self, *events):
            if events[0].payload.kind == "tool_request":
                raise RuntimeError("private tracing error")
            super().append(*events)

    recorder = FailingRecorder()
    executor = Executor(scenario)
    adapter = FakeModelAdapter([response("generated", finish="tool_calls", calls=(call(),))])
    result = asyncio.run(AgentExecutionLoop(adapter, executor, recorder=recorder).execute(scenario))
    assert result.termination == "trace_error" and result.trace_status == "incomplete"
    assert "private tracing error" not in repr(result) and not executor.calls
    kinds = [row.event.payload.kind for row in recorder.events(result.run_id, result.execution_id)]
    assert kinds == ["execution_started", "model_request", "model_response"]


@pytest.mark.parametrize(
    ("error", "reason", "terminal_event"),
    [
        (ModelErrorCode.TIMEOUT, "request_timeout", "limit"),
        (ModelErrorCode.CONNECTION, "model_error", "provider_failure"),
    ],
)
def test_provider_error_and_timeout_are_traced(scenario, error, reason, terminal_event):
    recorder = InMemoryTraceRecorder()
    adapter = FakeModelAdapter([ModelAdapterError(error)])
    result = asyncio.run(
        AgentExecutionLoop(
            adapter,
            Executor(scenario),
            recorder=recorder,
            limits=AgentLimits(request_timeout_seconds=1),
        ).execute(scenario)
    )
    assert result.termination == reason and result.trace_status == "complete"
    kinds = [row.event.payload.kind for row in recorder.events(result.run_id, result.execution_id)]
    assert "provider_failure" in kinds and kinds[-2] == terminal_event


def test_cancellation_is_traced_and_preserves_the_cancellation(scenario):
    async def run():
        reached = asyncio.Event()
        recorder = InMemoryTraceRecorder()

        class WaitingAdapter(FakeModelAdapter):
            async def generate(self, request):
                reached.set()
                await asyncio.Future()

        task = asyncio.create_task(
            AgentExecutionLoop(WaitingAdapter([]), Executor(scenario), recorder=recorder).execute(
                scenario
            )
        )
        await asyncio.wait_for(reached.wait(), 5)
        task.cancel()
        with pytest.raises(AgentExecutionCancelled) as error:
            await task
        result = error.value.result
        assert result.trace_status == "complete"
        assert [
            row.event.payload.kind for row in recorder.events(result.run_id, result.execution_id)
        ] == [
            "execution_started",
            "model_request",
            "cancelled",
            "execution_finished",
        ]

    asyncio.run(run())


def test_unknown_tool_commit_outcome_is_recorded_as_uncertain(scenario):
    class UncertainExecutor(Executor):
        def execute(self, call, *, deadline):
            raise ToolTransactionError(outcome_unknown=True)

    recorder = InMemoryTraceRecorder()
    adapter = FakeModelAdapter([response("first", finish="tool_calls", calls=(call(),))])
    result = asyncio.run(
        AgentExecutionLoop(adapter, UncertainExecutor(scenario), recorder=recorder).execute(
            scenario
        )
    )
    assert result.trace_status == "uncertain"
    failure = recorder.events(result.run_id, result.execution_id)[-2].event.payload
    assert (failure.kind, failure.outcome) == ("tool_error", "unknown")


def test_cancellation_during_trace_write_never_dispatches_the_tool(scenario):
    async def exercise():
        reached = asyncio.Event()
        release = Event()
        loop = asyncio.get_running_loop()

        class SlowRecorder(InMemoryTraceRecorder):
            def append(self, *events):
                if events[0].payload.kind == "tool_request":
                    loop.call_soon_threadsafe(reached.set)
                    if not release.wait(5):
                        raise RuntimeError("Test did not release recorder")
                return super().append(*events)

        executor = Executor(scenario)
        recorder = SlowRecorder()
        adapter = FakeModelAdapter([response("first", finish="tool_calls", calls=(call(),))])
        task = asyncio.create_task(
            AgentExecutionLoop(adapter, executor, recorder=recorder).execute(scenario)
        )
        try:
            await asyncio.wait_for(reached.wait(), 5)
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.set()
        with pytest.raises(AgentExecutionCancelled) as error:
            await asyncio.wait_for(task, 5)
        result = error.value.result
        assert not executor.calls and result.trace_status == "complete"
        rows = recorder.events(result.run_id, result.execution_id)
        assert [row.event.payload.kind for row in rows[-4:]] == [
            "tool_request",
            "tool_error",
            "cancelled",
            "execution_finished",
        ]
        assert rows[-3].event.payload.code == "cancelled"

    asyncio.run(exercise())
