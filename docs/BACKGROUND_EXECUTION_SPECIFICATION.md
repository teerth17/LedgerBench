# Background execution

The local API accepts one managed trial per HTTP submission. Set `LEDGERBENCH_SCENARIO_ROOT` to the absolute path of the repository's `scenarios` directory before starting the API. The server resolves the exact provider and model named in the request from its configured registry. The default registry offers offline `fake/scripted` and live OpenRouter, which uses the server-side `OPENROUTER_API_KEY`. The API is intended for a trusted local operator. See the [model adapter specification](MODEL_ADAPTER_SPECIFICATION.md#provider-selection).

Send `POST /api/v1/runs` with an exact scenario version and the provider, model, and mode to run. For example, replace `<configured model>` with a concrete OpenRouter model ID.

```json
{
  "run": {
    "scenario_key": "duplicate_refund",
    "scenario_version": "1.0.0",
    "model_provider": "openrouter",
    "model_name": "<configured model>",
    "execution_mode": "protected"
  },
  "generation": {"seed": 42}
}
```

The server validates the trial and commits it as queued before dispatch. It returns HTTP 202 with `run_id` and a `Location` header. Poll that URL to read persisted status, timestamps, execution termination, a trace identifier when available, and the evaluation status. A scored failure can have a completed run status. An execution failure has a failed run status and an unavailable evaluation. Missing or mismatched bindings return HTTP 422. An unavailable adapter or full queue returns HTTP 503.

`GET /api/v1/runs/options` lists configured providers, fixed offline model names or live model suggestions, and execution modes. It makes no inference calls. The run-status response includes the recorded scenario version, execution mode, seed, and an exact cents string when the evaluation has valid financial evidence. Unavailable loss is null. See the [benchmark runner](BENCHMARK_RUNNER_INTERFACE.md).

Each API process handles one run at a time, with up to 16 submissions in flight or waiting. A suite occupies one submission slot and executes its trials sequentially. The worker claims each run under its PostgreSQL row lock and commits the initializing status. Other dispatchers that see a claimed or terminal run skip it. Initialization, result recording, and failure handling use independent sessions. No session stays open during model requests. Financial tool results and trace recording keep their existing commit rules. Evaluation reads a consistent snapshot and records its result separately. See the [benchmark suite specification](BENCHMARK_SUITE_SPECIFICATION.md).

Normal shutdown drains the in-process queue. Submission and committed checkpoints are durable in PostgreSQL. Dispatch state lives in memory, so abrupt shutdown can leave queued, initializing, running, or evaluating runs without a terminal update. Status remains readable after restart. Automatic recovery and retry are deferred.

## Local verification

From `backend/`, configure [disposable PostgreSQL](../README.md#postgresql-integration-tests) and run the integration tests. The tests use offline adapters.

```powershell
uv run --locked pytest tests/integration/test_background_runs_db.py
```
