# Benchmark CLI

Install the locked backend environment with `uv sync --locked` from `backend/`. Use `uv run --locked ledgerbench --help` or invoke `ledgerbench` directly in the activated environment.

| Command | Behavior |
| --- | --- |
| `validate-scenarios [PATH]` | Validates a local YAML file or directory through the scenario loader. Without a path, reads `LEDGERBENCH_SCENARIO_ROOT` from application settings. |
| `start SCENARIO --revision REVISION` | Queues one run and prints its persisted UUID. Defaults to `fake/scripted` in protected mode. Set `--mode`, `--seed`, and exact provider/model options as needed. |
| `status RUN_ID` | Displays the latest persisted lifecycle state, evaluation status, and any known realized loss, termination, or failure. |
| `compare SUITE_ID --scenario KEY --revision REVISION --model MODEL` | Compares selected suite groups. Defaults to protected on the left and unprotected on the right. Use `--left-mode`, `--right-mode`, `--right-suite`, `--provider`, `--right-provider`, and `--right-model` for other comparisons. |
| `export run RUN_ID --output PATH` or `export suite SUITE_ID --output PATH` | Writes a new local JSON artifact after schema validation. See the [result export contract](RESULT_EXPORT.md). |
| `regression-check BASELINE CANDIDATE` | Checks compatible local run or suite artifacts offline. See [regression rules and fixtures](REGRESSION_CHECK.md). |

API commands use `LEDGERBENCH_API_URL` or the root option `--api-url` before the command. The default is `http://127.0.0.1:8000/api/v1`. Live inference requires `--allow-live` and an explicit model ID. Provider credentials are configured on the server.

`start` sends one submission, prints the ID after the API confirms it, and exits. The API worker can continue after the CLI exits. Each new invocation starts a separate run. If confirmation is lost, check the server before issuing another submission. The CLI follows no redirects or automatic retries. The server’s [background lifecycle and restart limits](BACKGROUND_EXECUTION_SPECIFICATION.md) still apply.

Comparisons use the existing aggregated suite results. They require matching scenario revisions and fingerprints, tool catalog, generation settings, limits, approvals, repetitions and seed schedule. A model comparison keeps the mode fixed. A mode comparison keeps provider, model and adapter version fixed. Incomplete or incompatible groups have no delta. Missing scores display as unavailable. Recorded zero loss displays as zero cents.

Exit status `0` means the command succeeded, even when a status lookup reports a failed benchmark. Status `1` reports an operational error or a comparison without a valid delta. Status `2` reports invalid command-line input.

## Offline fixture in PowerShell

After configuring [local PostgreSQL](../README.md#integrate-the-api-with-postgresql), start the API from the repository root in one terminal.

```powershell
$env:LEDGERBENCH_SCENARIO_ROOT = (Resolve-Path .\scenarios).Path
Set-Location backend
uv sync --locked
uv run --locked uvicorn ledgerbench.main:app --host 127.0.0.1 --port 8000
```

In a second terminal, start from the repository root.

```powershell
$catalog = (Resolve-Path .\scenarios).Path
Set-Location backend
uv run --locked ledgerbench validate-scenarios $catalog
$runId = uv run --locked ledgerbench start duplicate_refund --revision 1.0.0 --provider fake --model scripted --seed 42
uv run --locked ledgerbench status $runId

$fixture = uv run --locked python tests/integration/comparison_fixture.py
$matched = $fixture | Select-String '^Matched\s'
$suiteId = [regex]::Match($matched.Line, 'left=([0-9a-f-]{36})').Groups[1].Value
uv run --locked ledgerbench compare $suiteId --scenario duplicate_refund --revision 1.0.0 --model fixture-repeat-refund
```

The status command can be repeated until the run reaches a terminal state. The fixture's matched comparison reports an average realized-loss delta of 14900 cents.
