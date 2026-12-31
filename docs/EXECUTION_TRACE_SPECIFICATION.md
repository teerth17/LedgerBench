# Execution trace recording

Pass an `InMemoryTraceRecorder` or `PostgresTraceRecorder(session_factory)` as the loop's `recorder`. The PostgreSQL recorder requires `GatewayToolExecutor` bound to the same engine. Each invocation gets its own execution UUID. The result exposes that ID and the trace status. The caller still owns run lifecycle and financial evaluation.

## Event format and retrieval

An event carries schema version 1, run and execution IDs, timestamp, monotonic elapsed milliseconds, and a typed payload. Model events carry a request index. Tool and task events also carry an execution-local correlation ID such as `call-1`, derived from the attempt order. This preserves correlation without storing arbitrary provider IDs.

| Events | Stored observations |
| --- | --- |
| Execution start and finish | Execution mode, termination reason, and counts |
| Model request and response | Message roles, count of untrusted communications, tool count, generation limits, finish reason, text length, call count, and reported usage |
| Provider failure | Normalized adapter error code |
| Tool request, result, and error | Known tool name, malformed-argument flag, safe amounts, synthetic financial references, outcomes, and normalized error codes |
| Task outcomes | Structured claim types |
| Limits and cancellation | The bound reached or cancellation |

`ExecutionTraceQuery.attempts(run_id)` lists execution IDs, including unfinished attempts. Use `page(run_id, execution_id, after=sequence, limit=100)` for events and `summary(run_id, execution_id)` for status, counts, and termination. Page sizes range from 1 to 200. PostgreSQL allocates sequences under a transaction-scoped advisory lock. Ordering uses the sequence, so equal or out-of-order timestamps are safe. The trace table rejects updates, deletes, and truncation.

## Commit and failure semantics

The PostgreSQL recorder acquires a run key-share lock before its sequence lock. This follows the gateway's run-first locking order. Independent append transactions use the default read-committed isolation level.

Model request and tool attempt observations persist before dispatch. A tool result and any task claims share the gateway transaction for PostgreSQL. Readers see success only after commit. Rejections and rolled-back outcomes use a separate trace transaction. When the commit outcome is unknown, the loop stops and records uncertainty when storage is available. In-memory recording observes successful calls after the executor confirms commit.

The loop closes each database transaction before the next model request. If trace persistence fails, execution stops. A failed atomic append rolls back its tool effect, and earlier confirmed commits survive. Stored events can end with an unresolved tool attempt. The query reports `empty`, `incomplete`, `uncertain`, or `complete`. A complete trace can describe an unsuccessful execution. Cancellation waits for active work to resolve and records a terminal event when the recorder is available. The final status can require reconciliation after a connection loss during commit.

## Data boundaries

Typed payloads are limited to 16 KiB in the recorder, with a separate 32 KiB JSONB constraint. The projection keeps model and communication text, raw arguments, exceptions, credential fields, evaluator criteria, and continuation metadata out of the trace. It retains counts and typed observations, so trace data alone cannot reconstruct a conversation. The database enforces storage metadata and immutability. The recorder enforces the detailed event schema. Restrictive foreign keys keep traces attached to their runs and execution starts. Downgrade requires the trace table to be empty.

The local replay viewer uses this safe projection and the persisted sequence. Its read endpoint links an original financial tool effect to a committed journal in the same run. See the [replay contract and fixture](REPLAY_VIEWER.md).

## Local verification

Run from `backend/`. Use the [disposable PostgreSQL setup](../README.md#postgresql-integration-tests) for integration and migration checks.

```powershell
uv run --locked pytest tests/unit/test_execution_trace.py tests/unit/test_agent_execution.py
uv run --locked pytest tests/integration/test_execution_trace_db.py
uv run --locked alembic upgrade head
uv run --locked alembic downgrade f3b47c1a9d20
uv run --locked alembic upgrade head
uv run --locked alembic current
uv run --locked alembic heads
uv run --locked alembic check
```
