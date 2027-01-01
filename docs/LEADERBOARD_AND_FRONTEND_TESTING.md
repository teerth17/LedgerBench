# Leaderboard and frontend testing

The leaderboard defaults to an empty view. To display an explicitly approved snapshot, set `LEDGERBENCH_PUBLISHED_RESULTS_PATH` to its absolute path in the Next.js server environment. The application reads one bounded UTF-8 JSON file. It consumes the snapshot independently of the operational API and database. Artifact preparation, review, and publication remain operator steps.

## Published snapshot

The root contains `schema_version: "1.0"`, `audience: "published"`, and `cohorts`. Each cohort has a stable `id`, `scenario_key`, `scenario_version`, `conditions`, and `groups`.

- Conditions hold `content_sha256`, `source_sha256`, `catalog_sha256`, `configuration_sha256`, and the ordered `seeds` for planned repetitions. The configuration digest identifies the recorded shared experiment settings, including the configuration and evaluation versions, generation settings, execution limits, and approval thresholds. The publisher must ensure it represents the same settings across the selected groups.
- Groups reuse the aggregate identity, `configuration_status`, `counts`, `realized_loss`, and `task_outcomes` fields. `comparison` carries the same conditions plus the recorded `adapter_version`. Loss uses an exact nonnegative decimal cents string. The realized-loss denominator is the scored trial count.
- A group qualifies only when its revision, fingerprints, and seed schedule match its cohort, its configuration is consistent, and every planned trial is recorded, completed, and scored. Failed, cancelled, timed-out, missing, and unscored trials make that group ineligible. Fake-provider groups are excluded from the public view.
- Lower total realized loss ranks first, with the same number of trials for every qualifying model in a cohort. Equal loss shares a place, so positions can read 1, 1, 3. Provider and model identity stabilize the display order within ties. Protected and unprotected groups have independent ranks. Task outcomes and execution failure counts are shown separately.

The reader projects only the ranking fields. Include only reviewed public identifiers and aggregates in the snapshot. Keep prompts, communications, keys, raw traces, private criteria, and run identifiers out of it. The development test fixture under `frontend/tests/fixtures/published-rankings.json` demonstrates the contract with `audience: "fixture"`. The public reader rejects that audience.

## Offline browser verification

From `frontend/`, use Node.js 24:

```powershell
npm ci
npm run lint
npm run typecheck
npm run test:unit
npx playwright install chromium --only-shell
npm run test:e2e
```

Playwright starts Next.js on loopback port 3100 with its own generated output under `.next/e2e`, and its fixture API on port 8187. The suite covers desktop and mobile navigation, keyboard focus, scenario discovery, benchmark submission and status, replay, comparisons, tied rankings, and empty rankings. Tests use a labeled fixture snapshot supplied only to the development test server and block browser requests outside the local app. Both services start and stop with Playwright. They require neither PostgreSQL nor provider credentials. To run only the leaderboard browser checks, use `npm run test:e2e -- --grep leaderboard`.

Frontend CI installs the locked packages and Chromium headless shell, checks lint and types, and runs the contract and browser tests. Browser verification targets Chromium. The leaderboard does not create or publish artifacts.
