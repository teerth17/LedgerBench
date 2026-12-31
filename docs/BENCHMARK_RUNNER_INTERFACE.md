# Benchmark runner interface

The **Benchmarks** page submits one benchmark run using the scenario catalog, an exact revision and model ID, an execution mode, and an optional seed. Advanced settings expose temperature, output-token and call budgets, and run and request timeouts in whole seconds. The API validates the configuration and applies the scenario's limits. The default `fake / scripted` model returns one stop response without tools or task claims. PostgreSQL, the existing executor, and the evaluator still process the run normally.

OpenRouter is a live option. The operator must explicitly confirm the browser form, and provider usage and charges may apply. The server can suggest its configured `OPENROUTER_MODEL`; the operator can enter another exact model ID. Selection does not check live model availability. Credentials belong in the backend environment. The browser uses same-origin requests and receives no credentials.

## Local startup

Configure and start [local PostgreSQL](../README.md#integrate-the-api-with-postgresql) and apply the project's migrations. From the repository root in a PowerShell terminal, set the scenario directory in the shell that starts FastAPI.

```powershell
$env:LEDGERBENCH_SCENARIO_ROOT = (Resolve-Path .\scenarios).Path
Set-Location backend
uv run --locked uvicorn ledgerbench.main:app --host 127.0.0.1 --port 8000
```

In a separate terminal, from the repository root, run `cd frontend`, `npm ci`, and `npm run dev`. Open [http://localhost:3000/benchmarks](http://localhost:3000/benchmarks) and keep the default offline provider. If FastAPI uses a different address, set `LEDGERBENCH_API_URL` in the Next.js server environment to the API base, including `/api/v1`.

## Submission and status

- The Next.js server loads `GET /api/v1/scenarios` and `GET /api/v1/runs/options`. Options are derived from the server registry without inference calls.
- The browser sends one request through the same-origin relay to `POST /api/v1/runs`. The backend returns HTTP 202 and the persisted run ID. The form suppresses repeated sends while awaiting confirmation. If the response is lost, the run may already be queued. No submission is retried automatically.
- The status URL `/benchmarks?run=<uuid>` can be refreshed or bookmarked. It reads `GET /api/v1/runs/{run_id}` through the same-origin relay. Each successful nonterminal read schedules the next one after two seconds. Polling stops on terminal status, read error, or unmount. **Refresh status** issues a new read.
- The status page shows committed lifecycle checkpoints, timestamps, termination and failure codes, and the recorded evaluation. Valid realized loss uses exact cents, including zero. Unavailable financial evidence remains unavailable. A completed lifecycle can have a failed task evaluation.

The runner is for trusted local operators. The backend worker queue is process-local. The database retains committed runs after restart, but an abrupt stop may leave a run without a terminal checkpoint.

## Verification

Run `npm run lint`, `npm run typecheck`, and `node --test tests/benchmark-runner.test.mjs tests/scenario-catalog.test.mjs` from `frontend/`. With [disposable PostgreSQL](../README.md#postgresql-integration-tests) configured, run `uv run --locked pytest tests/integration/test_trial_providers_db.py tests/integration/test_background_runs_db.py` from `backend/`. These checks use offline adapters and mocked provider traffic.
