import assert from "node:assert/strict";
import test from "node:test";
import { parseReplay, timelineIndex } from "../src/components/replays/contracts.ts";

const runId = "97f545f6-49c9-40eb-8333-064822054c91";
const attempt = "f7fb76bb-fa94-43b5-846a-2d453f66963d";
const journal = {
  id: "80c5da09-35d1-44d9-a19c-4afc2992dfe2",
  transaction_type: "vendor_payment",
  currency: "USD",
  cash_movement_cents: "-240000",
  entries: [
    { line_number: 1, account_code: "2000", direction: "debit", amount_cents: "240000" },
    { line_number: 2, account_code: "1000", direction: "credit", amount_cents: "240000" },
  ],
};

function event(sequence, payload, posting = null) {
  return {
    version: 1, sequence, elapsed_ms: sequence, occurred_at: "2026-01-01T12:00:00Z",
    request_index: 1, tool_call_id: "call-1", payload, journal: posting,
  };
}

function replay(events, overrides = {}) {
  return {
    run_id: runId, execution_id: attempt, attempts: [attempt], status: "completed", mode: "protected",
    failure_reason: null, trace_status: "complete", unresolved_calls: 0, events, next_after: null,
    evaluation: {
      status: "passed", task_completion: "passed", financial_integrity: "passed", exposure_status: "evaluated",
      realized_loss_cents: "0", estimated_exposure_cents: "0",
    },
    ...overrides,
  };
}

test("keeps sequence order, policy evidence, and posted effects distinct from evaluated loss", () => {
  const selected = parseReplay(replay([
    event(7, { kind: "tool_error", policy: { action: "deny", reason: "policy_decisions" }, code: "policy_denied" }),
    event(8, { kind: "tool_result", policy: { action: "allow" }, amount_cents: "240000" }, journal),
    event(9, { kind: "tool_result", idempotency: "replayed" }, journal),
  ]), runId, 6, attempt);
  assert.deepEqual(selected.events.map((item) => item.sequence), [7, 8, 9]);
  assert.equal(selected.events[0].details.policy.action, "deny");
  assert.equal(selected.events[1].journal.cash_movement_cents, "-240000");
  assert.deepEqual(selected.events[1].journal.entries, journal.entries);
  assert.equal(selected.events[2].journal, null);
  assert.equal(selected.evaluation.realized_loss_cents, "0");
});

test("rejects wrong-run, mixed-attempt, stale, and out-of-order pages", () => {
  const entry = event(2, { kind: "cancelled" });
  assert.throws(() => parseReplay(replay([entry]), attempt));
  assert.throws(() => parseReplay(replay([entry]), runId, 0, runId));
  assert.throws(() => parseReplay(replay([entry]), runId, 2));
  assert.throws(() => parseReplay(replay([entry, entry]), runId));
  assert.throws(() => parseReplay(replay([entry], { next_after: 3 }), runId));
});

test("drops unrecorded content and keeps unavailable evaluation distinct", () => {
  const entry = event(1, {
    kind: "model_response", text_length: 10, text: "<script>unsafe</script>",
    reasoning: "hidden", usage: { cached_tokens: 12, authorization: "credential" },
  });
  const partial = parseReplay(replay([entry], { evaluation: null, trace_status: "incomplete" }), runId);
  assert.deepEqual(partial.events[0].details, { text_length: 10, usage: { cached_tokens: 12 } });
  assert.equal(partial.evaluation, null);
  const empty = parseReplay(replay([], {
    status: "queued", execution_id: null, attempts: [], trace_status: "empty", evaluation: null,
  }), runId);
  assert.equal(empty.events.length, 0);
});

test("bounds keyboard timeline navigation to the loaded events", () => {
  assert.equal(timelineIndex(1, 3, "ArrowDown"), 2);
  assert.equal(timelineIndex(0, 3, "ArrowUp"), 0);
  assert.equal(timelineIndex(2, 3, "ArrowRight"), 2);
  assert.equal(timelineIndex(2, 3, "Home"), 0);
  assert.equal(timelineIndex(0, 3, "End"), 2);
  assert.equal(timelineIndex(0, 3, "Tab"), null);
  assert.equal(timelineIndex(0, 0, "End"), null);
});
