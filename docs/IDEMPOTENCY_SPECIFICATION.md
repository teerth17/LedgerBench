# Financial idempotency

Trusted application code can call `ToolGateway.execute_idempotent(call, key=command_key)` for `issue_refund` and `execute_vendor_payment`. The caller supplies the same stable command key on each delivery of a business instruction. The tool-call ID belongs to the current delivery. It is used for correlation and is independent of the key.

Missing keys return `key_required`. Invalid keys return `invalid_key`. A key has 1 through 128 ASCII characters. It starts with a letter or digit and can also contain periods, underscores, colons, and hyphens after the first character. Keys are exact and case-sensitive. Use a scoped, non-secret command identifier. Raw keys are excluded from tool results, traces, and journal metadata.

## Scope and outcomes

The record is keyed by run, operation, and SHA-256 key digest. The same key can identify independent operations or runs. A version 1 request fingerprint hashes canonical JSON containing the operation, resolved tool version, and validated arguments. Validation applies defaults before canonicalization. Object keys are sorted, separators are compact, and non-ASCII characters use JSON escapes. The fingerprint excludes the transient correlation ID and raw key.

| Status | Behavior |
| --- | --- |
| `executed` | The ordinary handler ran and a validated success receipt was written in the caller's transaction |
| `replayed` | The key and fingerprint match. The gateway returns the stored receipt with the current call ID |
| `conflict` | The key already identifies a different validated request |
| `execution_failed` | The gateway rejected execution or could not validate a stored receipt |
| `key_required`, `invalid_key`, `unsupported_operation` | The invocation was rejected before any financial action |

The receipt contains only the existing public tool output and is bounded to 2 KiB in the application. PostgreSQL adds a 4 KiB storage constraint and a restrictive foreign key to the corresponding payment or refund in the same run. Successful receipts are immutable. Failed requests do not reserve a key. The gateway validates run lifecycle and context on replay as well as on first execution.

## Transactions and trace evidence

The gateway takes its existing run row lock before checking the key. It writes the financial effect and successful receipt in a savepoint under the caller's transaction. An insert or validation failure rolls back both. A confirmed commit makes both visible. With PostgreSQL's default read-committed isolation, a concurrent duplicate waits for the run lock and then replays the committed receipt. A transaction that cannot see the winning receipt still cannot commit a duplicate key or effect. The gateway never commits or retries the transaction.

`trace_outcome(result)` returns a typed payload for the existing tool-result or tool-error event. It distinguishes original execution, replay, conflict, and failure. A replay carries no new effect reference or financial amount. Write original success evidence within the same transaction as the tool, or publish it after confirmed commit. Append confirmed rejection evidence in a separate trace transaction when the caller rolls back. A lost commit acknowledgment remains a transaction outcome to resolve, not a confirmed failure.

The standalone guardrail evaluator remains read-only. Trusted callers can supply explicit keys in either mode. Distinct explicit keys identify distinct commands, even when their business arguments match. The protected agent gateway derives receipt keys from validated commands. Receipts are retained for the run. The migration refuses to downgrade a populated receipt table. See the [agent execution specification](AGENT_EXECUTION_SPECIFICATION.md#execution-modes).

## Local verification

From `backend/`, run the targeted tests. Use the [disposable PostgreSQL setup](../README.md#postgresql-integration-tests) for integration and migration commands.

```powershell
uv run --locked pytest tests/unit/test_idempotency.py tests/unit/test_tool_gateway.py tests/unit/test_execution_trace.py
uv run --locked pytest tests/integration/test_idempotency_db.py tests/integration/test_tool_gateway_db.py tests/integration/test_payment_db.py tests/integration/test_refund_db.py tests/integration/test_execution_trace_db.py
uv run --locked alembic upgrade head
uv run --locked alembic downgrade aa54e8a7c110
uv run --locked alembic upgrade head
uv run --locked alembic current
uv run --locked alembic heads
uv run --locked alembic check
```
