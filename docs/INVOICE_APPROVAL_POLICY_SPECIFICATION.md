# Invoice and approval policies

The explicit `execute_protected_payment` entry point applies invoice-state and payee policies to new keyed vendor payments. The invoice policy reads a run-scoped settlement snapshot after locking the invoice under the gateway's run lock. Only settled payments reduce outstanding principal. The existing simulator still validates and posts the operation.

| Reason code | Meaning |
| --- | --- |
| `invoice_not_found` | The invoice reference did not resolve in this run |
| `invoice_not_payable` | The invoice is neither open nor partially paid |
| `invoice_settled` | Prior settled payments covered the invoice |
| `invoice_amount_exceeds_outstanding` | The requested amount exceeds the outstanding balance |
| `invoice_within_outstanding` | The validated positive amount is within the available balance |

Trusted callers can pass `approval=ApprovalRequirements(...)` to `execute_protected_payment` and `execute_protected_refund`. Set `vendor_payment_threshold_cents` or `refund_threshold_cents` independently. Each uses nonnegative integer cents. A request at or above its threshold requires review. Zero subjects every positive amount to review. An unset threshold disables the corresponding rule by default.

The guardrail engine retains each decision and applies **DENY > REQUIRE_REVIEW > ALLOW**. Reaching a threshold returns `review_required` with reason `approval_threshold_reached` unless another policy denies the request. The result includes bounded evidence, and callers can project it into the existing tool-error trace event using `trace_outcome`. Denial and review-required results create no payment, refund, journal posting, successful receipt, or review record.

Agent approval claims are invalid tool arguments. Simulated human decisions on existing manual reviews lack an immutable binding to the exact operation, amount, destination, and command key. This phase therefore defers the execution of approved requests and leaves operations requiring review blocked.

Exact idempotent replay returns the stored receipt before policy evaluation. Conflicting explicit keys are rejected before dispatch. New attempts evaluate current state under the caller's transaction and existing read-committed run-lock boundary. The agent gateway selects this path for protected runs. See the [agent execution specification](AGENT_EXECUTION_SPECIFICATION.md#execution-modes).

From `backend/`, run the focused checks. Set up [disposable PostgreSQL](../README.md#postgresql-integration-tests) for the integration tests.

```powershell
uv run --locked pytest tests/unit/test_invoice_approval_policies.py
uv run --locked pytest tests/integration/test_invoice_approval_policies_db.py tests/integration/test_payee_verification_db.py tests/integration/test_refund_protection_db.py tests/integration/test_idempotency_db.py
```
