# Benchmark run management

`BenchmarkTrialService(session)` manages one trial per benchmark run. Each submission gets a new run UUID. The benchmark run owns the lifecycle and execution mode. The trial stores the exact scenario byte and content fingerprints, tool catalog fingerprint, model adapter identity and version, generation settings and optional seed, agent limits, and approval thresholds. Submission and initialization validate these bindings and adapter capabilities without calling the provider. Seeds are preserved as requested generation settings. Reproducibility depends on the adapter.

## Caller workflow

1. Create and commit a queued trial with `create(request, scenario=loaded, adapter=adapter, registry=registry)`. The caller supplies an already configured adapter and an exact loaded scenario version.
2. Initialize with `initialize(run_id, scenario=loaded, adapter=adapter, registry=registry)`. Commit to publish the running state and initialized ledger. The returned initialization and saved settings feed `GatewayToolExecutor` and `AgentExecutionLoop`. Supply the saved thresholds and limits to their constructors and the saved generation settings to the loop. Close the management transaction before calling the loop.
3. Record the returned result with `record_execution(run_id, execution)`. If the loop raises `AgentExecutionCancelled`, its result can be recorded before propagating cancellation. A normal stop moves the trial to evaluating. Timeouts, cancellation, and other abnormal terminations have distinct terminal states or termination reasons. Earlier committed effects remain part of the run. The recorded execution ID correlates trace queries within that run when a durable recorder was used.
4. After committing the evaluating status, collect the final state and run the existing evaluator. In a new write transaction, call `record_evaluation(run_id, result)` to persist the exact evaluator result and mark the run complete. A failed evaluation criterion is a completed, scored trial. For an initialization, execution, or evaluation exception without a result, roll back the failing transaction before calling `fail(run_id)` to record a stage failure.

Lifecycle writes lock the run first. The caller controls commit, rollback, and sequencing. The agent gateway applies the persisted mode and financial rules during execution. The scorer uses the same rules regardless of mode. Trial persistence holds settings and typed outcomes for trusted callers, including private evaluation criteria. Credentials, provider payloads, raw exceptions, and initial-baseline reconstruction stay outside trial persistence.

The existing run service remains available for low-level callers. Managed trials use a separate row, so existing runs require no backfill. A worker can commit `claim(run_id)` to enter `initializing` before calling `initialize(..., claimed=True)`. This lets independent dispatchers contend for a queued run under the existing row lock. See the [background execution specification](BACKGROUND_EXECUTION_SPECIFICATION.md).

## Local verification

From `backend/`, run the unit tests and configure [disposable PostgreSQL](../README.md#postgresql-integration-tests) for the integration tests.

```powershell
uv run --locked pytest tests/unit/test_benchmark_trials.py tests/unit/test_runs.py
uv run --locked pytest tests/integration/test_benchmark_trials_db.py tests/integration/test_run_persistence.py
```
