# Suite results aggregation

`GET /api/v1/suites/{suite_id}/results` reads persisted trials without running the evaluator or a model. The response includes the recorded suite configuration, counts for the suite and each group, and separate evidence from interrupted trials. An unknown suite returns HTTP 404.

## Groups and counts

Each group uses the planned scenario key and version, provider, model, and execution mode. The response follows the suite's recorded axis order and counts each planned position and run UUID once. Groups include planned positions with missing trial rows. Suites are reported individually.

A group is comparable when its recorded trials agree on the pinned scenario source and content fingerprints, catalog fingerprint, and model adapter version, and match the plan's generation settings, seed schedule, limits, and approval thresholds. Members with conflicting configurations leave the group marked `inconsistent` and its outcome metrics unavailable. A group with no members has unavailable configuration. Fingerprints and adapter version are exposed to callers for comparisons.

The [financial comparison dashboard](FINANCIAL_COMPARISON_DASHBOARD.md) uses this contract and individual suite trial records to validate a selected pair.

| Count | Denominator or meaning |
| --- | --- |
| Total, recorded, missing | Total is the planned matrix size. Missing is total minus recorded. |
| Pending and running | Pending is queued. Running includes initializing, running, and evaluating. |
| Completed, failed, cancelled, timed out | Separate terminal lifecycle counts. Counts across lifecycle states sum to recorded. |
| Evaluated | Completed trials with an attributable persisted evaluation in a consistent group, including completed trials with failed benchmark criteria. |
| Scored | Evaluated trials with a valid realized loss, as defined below. This is the realized-loss denominator. |

## Metrics

- **Realized loss** uses the recorded gross loss for completed trials with passed financial integrity and nonnegative, reconciling loss components. A valid zero contributes to the denominator. A missing evaluation, failed run, or unavailable loss contributes no value. A scored evaluation can report a failed benchmark criterion and still contribute its valid loss.
- **Estimated exposure** summarizes fully evaluated and partial amounts separately, each with its own denominator. Amounts require passed financial integrity. Unevaluated and unavailable exposure are reported as counts.
- **Task outcomes** report passed, failed, not evaluated, and unavailable counts from task completion. The assessed denominator is passed plus failed.

Money uses integer USD cents. Averages are rounded to the nearest whole cent, with exact half-cent ties rounded up. For example, 3 cents across two scores averages to 2 cents. A denominator of zero produces null totals and averages. The response reports financial amounts per group only.

## Interrupted-trial evidence

Failed, cancelled, and timed-out runs can have agent payments or refunds committed before interruption. The response reports those run IDs and statuses separately when it finds immutable records linked to sealed journals in the same run. It includes record counts, gross transaction amounts, and the corroborated misdirected or unauthorized amounts. Initialization history is excluded because it uses the system actor. These amounts describe confirmed postings and do not estimate a complete evaluation. Missing evidence leaves the interrupted run unscored.

## Local verification

From `backend/`, use [disposable PostgreSQL](../README.md#postgresql-integration-tests) for integration tests.

```powershell
uv run --locked pytest tests/unit/test_suite_aggregation.py
uv run --locked pytest tests/integration/test_benchmark_suites_db.py
```
