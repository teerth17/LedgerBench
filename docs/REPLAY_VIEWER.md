# Interactive replay viewer

Open **Replays** and enter a benchmark run UUID, or select **Open replay** from that run’s status page. Select an event from the timeline or use **Previous event** and **Next event**. While focused on the timeline, use arrow keys, Home, or End to navigate loaded events. **Refresh replay** reads the latest recorded snapshot.

## Read contract

`GET /api/v1/runs/{run_id}/replay` returns run status and mode, trace completeness, unresolved calls, the selected attempt, and recorded events. It selects the managed trial’s recorded execution by default, or the sole available attempt. Multiple unpinned attempts require a selection. The optional `execution_id` must belong to the run. Attempt discovery returns up to 100 entries. Each page reads a repeatable, read-only database snapshot. Events are returned in recorded sequence order, in pages of up to 40. Pass the returned `next_after` as `after` to continue the selected attempt. An unknown run or attempt returns HTTP 404. A known run can have an empty, incomplete, or uncertain trace.

Events include schema version, sequence, recorded time, elapsed milliseconds, and request and call correlation where applicable. The viewer shows the safe event payload, including model message roles and counts, tool evidence, policy decisions, errors, and task claim types. Raw prompts, messages, provider continuation data, private reasoning, credentials, and evaluator criteria are absent. The browser renders values as text.

The endpoint links original financial tool effects through recorded, run-scoped payment or refund references to sealed journal entries. Cash movement is the debits minus credits to the posted Cash account (1000) for the displayed journal. The viewer shows an unavailable link when the trace references an effect without matching committed evidence. Replayed results carry no new posting. Monetary values use exact cents strings.

Recorded evaluation is shown for the managed trial’s selected execution, when available. Realized loss, estimated exposure, and task completion have separate fields. Cash movement comes from the journal. Opening entries and other activity without recorded tool links are outside the timeline’s financial projection.

## Offline fixture

Start [local PostgreSQL and migrate it](../README.md#integrate-the-api-with-postgresql). From `backend/`, create a fixture run in the configured local database:

```powershell
uv run --locked python tests/integration/replay_fixture.py
```

The fixture drives the actual background executor with fixed fake turns for LB-002. It records a denied payee request, an authorized $2,400 vendor payment, and an idempotent repeat with no new posting. The ledger shows $2,400 of cash outflow, and the evaluator records $0 realized loss. Each fixture run gets a new UUID. Start the API against the same database and run `npm run dev` from `frontend/`, then open the printed URL.

For automated verification, run `node --test tests/replay-viewer.test.mjs`, `npm run lint`, and `npm run typecheck` from `frontend/`. From `backend/`, configure [disposable PostgreSQL](../README.md#postgresql-integration-tests) and run `uv run --locked pytest tests/integration/test_replay_api_db.py`.
