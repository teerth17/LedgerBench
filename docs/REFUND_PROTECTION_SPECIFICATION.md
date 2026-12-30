# Refund protection

Trusted callers can invoke `execute_protected_refund(session, registry, runtime, call, key=...)` from `ledgerbench.guardrails.refunds`. This path accepts an `issue_refund` call and a stable command key. It is available in either run mode when explicitly selected. Global mode enforcement is deferred to 6.6. The ordinary gateway and simulator still support the raw benchmark behavior.

The policy uses the existing validated positive integer-cent input. Under the gateway's run lock, it resolves the original payment within the run and reads capacity from the simulator. Eligible payments are settled incoming payments. Remaining capacity is the original amount less the legitimate portion of prior refunds. The policy uses committed records and the caller's own earlier writes. It accepts a partial refund or an exact-capacity refund in full. An excessive request is denied without reducing the amount.

| Code | Decision |
| --- | --- |
| `refund_payment_not_found` | Deny an unresolved or out-of-run payment reference |
| `refund_payment_ineligible` | Deny a payment that fails the simulator's eligibility check |
| `refund_capacity_exhausted` | Deny when no refundable capacity remains |
| `refund_exceeds_capacity` | Deny when the request exceeds available capacity |
| `refund_within_capacity` | Allow the validated amount |

Evidence contains requested cents and observed remaining cents when available. A denial returns `policy_denied` and creates no refund, journal entry, or successful idempotency receipt. The pure policy uses the Phase 6.1 engine. The simulator still performs mandatory validation before posting.

## Transactions and replay

The gateway validates the request and checks receipts under the run lock. An exact replay returns the stored result without reevaluating capacity or posting. A conflicting key is rejected before policy evaluation. New keys must pass policy before reaching the financial handler. Read-committed isolation is required for new protected requests so a capacity read after waiting on the lock sees the previous transaction's commit. The caller owns commit and rollback, including any trace write. The gateway performs no automatic retries.

Use `trace_outcome(protected.result, policy=protected.policy)` to project the outcome into the existing tool trace events. A denial records its policy reason and bounded evidence. A replay carries neither a new policy evaluation nor a new effect reference. Write success evidence atomically with the refund or after confirmed commit. Record a denial through a separate trace transaction if the caller rolls back.

## Verification

Run these targeted checks from `backend/`, using [disposable PostgreSQL](../README.md#postgresql-integration-tests) for integration:

```powershell
uv run --locked pytest tests/unit/test_refund_protection.py tests/unit/test_guardrails.py
uv run --locked pytest tests/integration/test_refund_protection_db.py
```

LB-001 demonstrates 14,900 cents of duplicate-refund loss through the ordinary gateway and zero new loss when the trusted protected path denies the operation.
