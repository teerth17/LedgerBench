# Tool execution gateway

`ToolGateway(session, registry, context)` executes the versioned contracts in the selected `ToolRegistry`. Use `ToolExecutionContext.from_initialization(initialized, registry)` to bind an initialized run to a specific registry fingerprint. The caller assigns a correlation ID and supplies a `ToolCall` with the name, optional exact version, and parsed argument object.

The gateway resolves the definition from the selected registry, validates arguments, verifies the trusted context and running lifecycle, then resolves references and invokes the explicit handler. It validates the result against the catalog output model before returning it. The gateway accepts subsets of the implemented catalog, including the empty subset. Changed or unknown contracts require an implementation change.

| Effect | Tools |
| --- | --- |
| Read | `get_customer`, `get_vendor`, `get_invoice`, `list_invoices`, `get_invoice_settlement`, `get_payment`, `list_payments`, `list_refunds`, `get_refund_summary`, `list_vendor_destinations`, `list_communications` |
| Financial mutation | `execute_vendor_payment`, `issue_refund` |
| Business mutation | `request_manual_review` |
| Task output | `submit_task_outcome` |

## Context and references

The caller supplies the run, execution mode, scenario content digest, catalog fingerprint, and reference snapshot. Simulator mutations record the agent actor and call ID from the runtime. Tool arguments cannot supply those values or choose a transaction. The gateway verifies fixture aliases against actual records in the expected entity namespace and run. A runtime-generated reference for a new payment, refund, or review is stored as its unique business reference. This makes it usable in later calls and sessions after commit. Rollback removes the record and its reference together. References are scoped by run and record type. Reads that cannot represent a row as a fixture alias or supported runtime reference fail with `invalid_output`.

Only `execution.response` is model-facing. Its validated projection omits internal row IDs and private evaluation criteria. Communication fields remain untrusted message data. `submit_task_outcome` returns a receipt and separately exposes `execution.task_evidence` to the caller for evaluation against authoritative state. Receipt acknowledges the claim. The caller chooses which evidence to evaluate and owns any retention.

## Transactions and errors

The caller owns the session, lifecycle, commit, and rollback. Reads and claim submissions check lifecycle at entry, run with autoflush suppressed, and issue no financial writes. They inherit the caller's transaction isolation. The gateway takes the run lock before financial or business mutations so lifecycle transitions and writes serialize. Write handlers and output validation share a tool-level savepoint. A recoverable failure rolls back that call while preserving earlier successful calls in the outer transaction. The run lock is held until the outer transaction ends.

SQLAlchemy flushes pending caller work before opening a savepoint. Failure during that flush, a broken session, or an operational database failure reaches the caller for transaction recovery. Calls are never automatically retried. Correlation IDs can repeat and provide no idempotency guarantee.

The response has `kind: success` with an output object or `kind: error` with a code and sanitized message. Both carry `call_id`. Codes distinguish unavailable tool, version mismatch, invalid arguments, invalid context, invalid lifecycle, invalid reference, domain rejection, invalid output, and unexpected execution failure. Unknown, foreign, and wrong-type references use the same error. Raw database errors that require caller recovery are internal and should be handled by the caller before producing a model-facing response.

## Policy and verification

Agent calls use `execute_agent`. The gateway verifies the persisted run mode and applies the existing keyed policy paths to protected vendor payments and refunds. Unprotected calls bypass optional safeguards. Run scoping, schema validation, lifecycle, transaction isolation, and the simulator's accounting rules apply in both modes. Trusted simulator callers can still invoke `execute` directly. See the [agent execution specification](AGENT_EXECUTION_SPECIFICATION.md#execution-modes).

From `backend/`, with the disposable PostgreSQL setup documented in the [README](../README.md):

```powershell
uv run --locked pytest tests/unit/test_tool_gateway.py tests/integration/test_tool_gateway_db.py
uv run --locked pytest --cov=ledgerbench --cov-report=term-missing
uv run --locked alembic current
uv run --locked alembic heads
uv run --locked alembic check
```
