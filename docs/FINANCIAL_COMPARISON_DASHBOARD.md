# Financial comparison dashboard

From **Comparisons**, enter a suite UUID. Leave the second UUID blank to compare two groups in the same suite. Use the group selectors to choose a scenario revision, provider/model, and mode for each side. The link `/comparisons?left=<suite-id>&right=<suite-id>` opens the same suite selection. Use **Load results** to refresh persisted metrics.

The Next.js server reads the existing `GET /api/v1/suites/{suite_id}/results` and `GET /api/v1/suites/{suite_id}` endpoints. Financial values retain their exact integer cents through server parsing. Individual recorded execution IDs link to replay. A trial with no recorded execution ID links to its run status. Confirmed postings from interrupted trials remain trial evidence.

## Matching and metric coverage

- Groups must share a scenario key and revision, content and source fingerprints, and tool catalog fingerprint. Compare models within a fixed mode or compare modes for the same provider/model and adapter version. Independent suites can repeat the same configuration.
- The suite configuration version, generation settings, limits, approval thresholds, repetition count, and seed schedule must match. The seed schedule follows the suite’s effective base seed, which defaults to zero, plus the zero-based repetition. Each recorded repetition is checked against its expected seed.
- Incompatible settings are listed above the recorded metrics. Missing configuration evidence leaves compatibility unverified.
- The shared-scale realized-loss chart and right-minus-left average delta require a valid score for every planned trial on both sides. The delta uses the recorded whole-cent averages. The exposure chart requires a fully evaluated exposure amount for every planned trial on both sides. Partial estimates appear separately in the table.
- The table shows each group’s observed totals and averages with their own denominators. Task outcomes and execution failures have separate counts. Missing or invalid evaluations remain unavailable. A scored zero remains zero.

Suite progress and aggregates are read separately. A run may advance between those reads. Paired financial comparisons require both recorded trial populations and the relevant persisted metric to be complete.

## Offline fixtures

Configure and migrate [local PostgreSQL](../README.md#integrate-the-api-with-postgresql). From `backend/`, run:

```powershell
uv run --locked python tests/integration/comparison_fixture.py
```

The script writes synthetic trials through the existing services and runs the completed fixture suites using offline fake adapters. Start FastAPI against that database and `npm run dev` in `frontend/`, then open the printed links.

| Link | Expected view |
| --- | --- |
| Matched | Two repetitions per group. The duplicate-refund model averages $0 protected and $149 unprotected. Compare it with the inactive model in the same mode to inspect the model comparison. |
| Incompatible | The second suite has a different base seed. The dashboard explains the mismatch and suppresses the delta. |
| Incomplete | The fixture leaves the trial records queued. Scored counts are zero and financial metrics are unavailable. |
| Empty | The dashboard opens without a suite selection. |

From `frontend/`, run `node --test tests/comparison-dashboard.test.mjs`, `npm run lint`, and `npm run typecheck`. From `backend/`, run `uv run --locked pytest tests/unit/test_suite_aggregation.py` and, with [disposable PostgreSQL](../README.md#postgresql-integration-tests), `uv run --locked pytest tests/integration/test_comparison_fixture_db.py`.
