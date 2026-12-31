# Scenario explorer

The workspace at `/scenarios` lists scenario revisions from `GET /api/v1/scenarios`. Search accepts scenario keys, published benchmark IDs, names, descriptions, revisions, and tags. Category and difficulty filters apply together. Expand a revision to see its expected loss cap, invoice targets, additional refund limits, and escalation requirement.

The API uses the validated registry loaded from `LEDGERBENCH_SCENARIO_ROOT` at startup. Scenario keys and versions identify revisions. Published IDs such as `LB-001` come from matching catalog filenames. The response includes only catalog metadata and the displayed outcome targets. It omits raw evaluation rules, fixture references, communications, source paths, and credentials. The agent-task projection stays separate. Monetary targets use decimal strings of USD cents to preserve exact amounts in the browser. These are authored targets. Measured results come from benchmark runs.

The Next.js server fetches the catalog at request time. Its default API base URL is `http://127.0.0.1:8000/api/v1`. Set the server-side `LEDGERBENCH_API_URL` in the frontend environment for a different host, port, or API prefix. A configured empty directory returns HTTP 200 with an empty catalog. An unconfigured registry returns HTTP 503. The explorer shows loading, unavailable, empty-catalog, and no-match states.

## Start with the repository catalog

Set up the [API environment](../README.md#local-development-setup), then start the API from the repository root.

```powershell
$env:LEDGERBENCH_SCENARIO_ROOT = (Resolve-Path .\scenarios).Path
Set-Location backend
uv run --locked uvicorn ledgerbench.main:app --host 127.0.0.1 --port 8000
```

From the repository root in a second terminal, install and start the frontend.

```powershell
Set-Location frontend
npm ci
npm run dev
```

Open [the scenario explorer](http://localhost:3000/scenarios). The repository catalog shows three revisions. Search for `LB-003`, then expand its details to check that the expected invoice balance is $600.00. Search for an unrelated term to check the no-match state.

## Verify an empty catalog

Stop the API and create an empty temporary directory. Set the catalog root to it and restart the API from `backend/` using the same command. Reload the explorer to see the empty-catalog state. Stop the API to check the unavailable state and the retry control.

```powershell
$emptyCatalog = Join-Path ([IO.Path]::GetTempPath()) ("ledgerbench-catalog-" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $emptyCatalog
$env:LEDGERBENCH_SCENARIO_ROOT = $emptyCatalog
```

Restart the API with the original catalog root to restore the repository catalog. The registry is loaded once per API process.
