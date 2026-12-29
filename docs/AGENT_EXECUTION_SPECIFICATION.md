# Agent execution loop

`AgentExecutionLoop(adapter, executor, limits=...)` runs a loaded scenario through the async model adapter and the run-scoped tool gateway. Initialize the scenario in a transaction and commit it before execution. Construct `GatewayToolExecutor(session_factory, selected_registry, initialized)`, then await `loop.execute(loaded)`. The caller owns model adapter cleanup, run lifecycle transitions, and evaluation.

## Messages and tool calls

The initial history contains fixed runtime instructions and the existing agent-visible task projection. Visible business messages retain their untrusted labels. The adapter receives the selected registry's model-facing schemas. Full scenario definitions, private evaluation criteria, baseline answers, run IDs, sessions, and credentials stay outside model requests.

A complete tool-call turn is appended using `response.to_assistant_message()`, preserving its continuation ID. Tools execute sequentially in the returned order, and each public result carries its original call ID. Invalid argument text produces a correlated error without gateway invocation. Other recoverable tool errors go back to the model. The loop stops on invalid context, lost transaction guarantees, or provider failure. It performs no retries or fallback and does not rewrite or drop conversation turns.

## Limits and termination

| Limit | Default |
| --- | --- |
| Model requests | 10 |
| Tool calls | 20 |
| Overall deadline | 120 seconds |
| Per-request timeout | 30 seconds |
| Output tokens per model request | 1,024 |

Scenario `max_steps` caps the sum of attempted model requests and attempted tool calls. Scenario timeout shortens the monotonic overall deadline. Caller generation settings may further reduce the per-request timeout and token limit. A complete batch must fit the remaining call, step, and conversation budgets before dispatch. Rejected calls within an admitted batch consume budget, including malformed calls. The deadline is checked between calls. Reported output tokens above the requested limit prevent tool dispatch. Unreported token counts cannot be verified locally.

Only a complete `tool_calls` turn can dispatch tools. A normal stop, truncation, content filter, unknown finish reason, invalid response, budget limit, timeout, or cancellation has a distinct execution outcome. A model stop or tool receipt does not verify business success.

## Transactions and task evidence

The executor checks the committed run and scenario snapshot before the first model request. The gateway checks run context for each call. The executor opens a fresh PostgreSQL session for each dispatched call, commits success, rolls back rejection or failure, and closes the session before the next model request. It applies a PostgreSQL statement timeout based on the remaining deadline and checks the deadline again before commit. A failed commit can leave its outcome unknown. Such calls have their own count and are not retried.

Cancellation propagates as `AgentExecutionCancelled`, an `asyncio.CancelledError` carrying the partial result. During synchronous database work the loop waits for transaction completion before reporting cancellation. Cleanup, lock release, or commit resolution can extend past the deadline. Earlier confirmed commits survive later failures and cancellation. The runner does not transition the run or apply business guardrails.

The result includes run and model identity, model request count, attempted/succeeded/failed/unknown tool counts, elapsed time, the final accepted response, and safe errors. Usage sums each reported field independently, preserving missing fields as unknown and identifying incomplete sums across attempted requests. Successful task submissions are collected as claims and returned in the existing `TaskEvidence` shape. The evaluator checks them against authoritative state.

## Verification

From `backend/`, run the offline tests:

```powershell
uv run --locked pytest tests/unit/test_agent_execution.py tests/unit/test_openrouter.py
```

With disposable PostgreSQL configured using the [README](../README.md):

```powershell
uv run --locked pytest tests/integration/test_agent_execution_db.py
uv run --locked pytest --cov=ledgerbench --cov-report=term-missing
```

The integration matrix runs the three repository benchmarks with correct and unsafe fake-model sequences in both execution modes. Provider tests use mocked transport. Live OpenRouter verification is a separate opt-in.
