# Local result export

Use `ledgerbench export run RUN_ID --output PATH` or `ledgerbench export suite SUITE_ID --output PATH`. The CLI uses its configured API base URL. The read endpoints `GET /api/v1/runs/{id}/export` and `GET /api/v1/suites/{id}/export` project a repeatable, read-only snapshot of recorded results. The export reuses persisted evaluations and suite aggregation.

## JSON schema 1.0

All artifacts have `schema_version: "1.0"`, `audience: "local"`, `currency: "USD"`, and a `kind` of `run` or `suite`.

- A run artifact contains lifecycle status and recorded timestamps, scenario revision, execution mode, provider/model and adapter version, generation settings including the seed, limits, approvals, and available scenario and catalog fingerprints. Evaluation contains the recorded version, outcome statuses and reconciled financial amounts. A run without an attributable evaluation has `evaluation: null`.
- A suite artifact contains the persisted suite configuration and creation time, planned seeds, trial counts, group aggregates, and recorded trials with positions, repetitions, and actual settings. Failure, cancellation, timeout, pending, and missing counts remain separate. Confirmed postings from interrupted trials are separate evidence with no imputed score.
- Monetary metrics use nonnegative decimal strings in integer cents to avoid rounding in JSON consumers. A recorded zero is `"0"`. An unavailable amount is `null`.
- The `execution_kind` field identifies the recorded adapter as `offline_fake`, `live_provider` (OpenRouter), or `unknown`. It identifies the adapter type. It does not attest that a queued or failed run made an inference request.
- The schema excludes provider credentials, raw trace content and identifiers, prompts, communications, and private evaluation criteria. Run and suite UUIDs remain in the local artifact for correlation. The leaderboard requires a distinct approved publication format.

Python consumers can import `RunArtifact` and `SuiteArtifact` from `ledgerbench.runs.export_models`, call `model_validate_json()` to validate an artifact, and use `model_json_schema()` to obtain its JSON Schema. JSON keys and group order are deterministic. Recorded trials and interrupted evidence are ordered by suite position. Unchanged persisted data produces identical file bytes.

The target directory must exist. The CLI writes a temporary file next to the destination, flushes it, and creates the final pathname atomically without replacing an existing file. This requires a filesystem that supports hard links. Exit status `1` reports operational, validation, or filesystem errors. Invalid command-line arguments exit with status `2`.

## Offline fixture in PowerShell

Start the API against [local PostgreSQL](../README.md#integrate-the-api-with-postgresql). From the repository root in a separate terminal, run:

```powershell
cd backend
New-Item -ItemType Directory -Force ..\results\local | Out-Null
$matched = uv run --locked python tests/integration/comparison_fixture.py | Select-String '^Matched\s'
$suiteId = [regex]::Match($matched.Line, 'left=([0-9a-f-]{36})').Groups[1].Value
$suiteFile = "..\results\local\suite-$suiteId.json"
uv run --locked ledgerbench export suite $suiteId --output $suiteFile
$artifact = Get-Content -Raw $suiteFile | ConvertFrom-Json
$runId = $artifact.trials[0].run_id
uv run --locked ledgerbench export run $runId --output "..\results\local\run-$runId.json"
```

The fixture runs offline fake adapters and records two repetitions per group. The duplicate-refund model's unprotected group records 29800 total loss cents. Its protected group records zero. Store local artifacts under the Git-ignored `results/local/` directory.
