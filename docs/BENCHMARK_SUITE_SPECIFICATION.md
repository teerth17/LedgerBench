# Benchmark suites

Submit a suite to `POST /api/v1/suites` on the configured local API. Supply a client-generated UUID as `submission_id`, exact scenario keys and versions, named models, execution modes, and a repetition count.

```json
{
  "submission_id": "2076c516-f9d8-46bb-a27f-5cea328d89a4",
  "scenarios": [{"key": "duplicate_refund", "version": "1.0.0"}],
  "models": [{"provider": "openrouter", "name": "example/model:free"}],
  "execution_modes": ["protected", "unprotected"],
  "repetitions": 2,
  "generation": {"seed": 42}
}
```

Replace the example model ID with the concrete OpenRouter model you intend to run. Each entry names an exact provider and model, and a suite may mix providers registered on the server. Model names can overlap across providers. The registry validates every selection before storing the suite. One invalid selection rejects the submission atomically. See the [model adapter specification](MODEL_ADAPTER_SPECIFICATION.md#provider-selection).

The matrix has at most 32 trials. Each axis must be nonempty and unique. The order is scenario, model, mode, then repetition. Configuration version `1.0` assigns `generation.seed + repetition - 1` with one-based repetition numbers and a default base of zero. Every scenario, model and mode in the same repetition receives the same seed. Per-trial configuration records the exact source and content digests, the adapter version and catalog digest, the generation settings, execution mode, limits and approval thresholds. Every trial initializes fresh business state through the existing scenario initializer. A seed provides matched inputs. Reproducibility of model output depends on the adapter and provider.

The API commits the suite and all trial memberships together and returns HTTP 202 with the suite UUID and a status URL. The same submission UUID and configuration return the original suite without dispatching again. Reusing the UUID with a different configuration returns HTTP 409. Submit the saved configuration with a new UUID for an independent repeat.

The background worker handles suites sequentially in one queue slot. Individual trial failures are recorded and later trials continue. Poll the suite URL for lifecycle counts, ordered trial outcomes, termination, and trace identifiers. A finished suite has terminal results for each run. An incomplete suite has missing trial rows. A scored trial can report zero loss. Failures, cancellations, and unavailable scores have a null financial result. Suite progress contains no financial aggregate.

The configuration and trial checkpoints survive a restart. Dispatch stays in memory, so an interruption can leave queued or active trials with no terminal outcome. Repeating a submission ID does not resume execution. The ordinary runner and its financial safeguards are shared with single-run dispatch.

Use the suite's `/results` endpoint for read-only, per-group summary metrics. See the [results aggregation specification](RESULTS_AGGREGATION_SPECIFICATION.md).

## Local verification

Use [disposable PostgreSQL](../README.md#postgresql-integration-tests) for integration tests. Run from `backend/`.

```powershell
uv run --locked pytest tests/unit/test_benchmark_suites.py
uv run --locked pytest tests/integration/test_benchmark_suites_db.py tests/integration/test_background_runs_db.py tests/integration/test_postgres.py::test_alembic_upgrade_matches_linear_head
```
