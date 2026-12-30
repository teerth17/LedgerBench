# Guardrail policy interface

`PolicyEngine(tools, policies).evaluate(runtime=..., call=..., state=...)` produces a `PolicyEvaluationResult`. The selected tool registry resolves the exact name and any requested version, then validates the arguments against that tool's existing input model. The engine builds `PolicyContext` from the trusted gateway runtime binding and resolved tool. It verifies the catalog fingerprint, run, reference scope, and agent actor before invoking a policy.

## Registry and state

A `PolicyRegistration` has a stable lowercase key, version, nonempty set of applicable tool names, and a synchronous callback. `PolicyRegistry` copies the registrations, rejects repeated keys even across versions, and evaluates exact matches in lexical key order. The caller selects the registry. Model arguments supply neither policy configuration nor trusted context.

Callbacks receive immutable context, their own validated tool argument snapshot, and a `PolicyFinancialState` containing only observations authorized and selected by the caller. Supported observations use the simulator's invoice settlement, refund totals, and vendor destination read contracts. Each observation must belong to the same run. The caller is responsible for resolving and authorizing logical references and building a fresh snapshot. Callbacks are trusted application code and must be pure, synchronous, and deterministic. The interface supplies no database session, service, provider, or evaluator criteria.

## Decisions and errors

Each callback returns a typed `PolicyDecision` with a structured reason and optional bounded numeric or boolean evidence. All applicable policies are evaluated and their decisions are retained. **DENY** takes precedence over **REQUIRE_REVIEW**, which takes precedence over **ALLOW**. An empty or nonmatching registry yields **ALLOW** with `no_applicable_policy` evidence.

Invalid context or arguments, unknown tools or versions, callback exceptions, and invalid decisions produce typed failures. An evaluation failure has status `failed` and a fail-closed **DENY** recommendation. A policy denial has status `evaluated` and its own reason. Exceptions and malformed returns contribute only failure codes and, when applicable, a registered policy identity.

`PolicyEvaluationEvidence` contains the safe aggregate and per-policy outcomes. It fits the existing trace payload budget. The current trace writer accepts a closed union of event types. Persisting this evidence will require an explicit policy event variant when enforcement is connected.

## Transaction and integration boundary

Evaluation performs no I/O and owns no transaction or lock. Future enforcement should validate the action and acquire the gateway's existing run lock, read authorized facts within that transaction, then evaluate and perform any allowed mutation before releasing the lock. An earlier snapshot or a separate transaction can leave a check-then-act race. The gateway retains transaction ownership and mandatory ledger checks.

Phase 6.1 leaves both execution modes on the existing gateway path. It supplies the evaluation interface for future enforcement. Review creation and concrete financial rules are separate subphases.

## Local verification

From `backend/`, run the offline policy tests:

```powershell
uv run --locked pytest tests/unit/test_guardrails.py
```

For the routine regression, configure [disposable PostgreSQL](../README.md#postgresql-integration-tests) and run `uv run --locked pytest --cov=ledgerbench --cov-report=term-missing`.
