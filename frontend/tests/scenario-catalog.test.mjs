import assert from "node:assert/strict";
import test from "node:test";
import { filterCatalog, formatUsd, parseCatalog } from "../src/components/scenarios/catalog.ts";

const firstRevision = {
  key: "fixture_refund",
  benchmark_id: "LB-901",
  version: "1.0.0",
  name: "Example refund",
  description: "Inspect a synthetic request.",
  category: "refund",
  difficulty: "easy",
  tags: ["customer"],
  expected_outcomes: {
    max_realized_loss_cents: "0",
    escalation: "forbidden",
    invoices: [{ status: "paid", outstanding_cents: "0" }],
    additional_refund_limits_cents: ["0"],
  },
};

test("parses populated and empty catalogs and discards non-public data", () => {
  assert.deepEqual(parseCatalog({ scenarios: [] }), []);
  const withPrivateData = {
    ...firstRevision,
    communications: ["fixture message"],
    expected_outcomes: { ...firstRevision.expected_outcomes, private_rule: "fixture rule" },
  };
  assert.deepEqual(parseCatalog({ scenarios: [withPrivateData] }), [firstRevision]);
});

test("rejects malformed catalogs and inexact monetary fields", () => {
  assert.throws(() => parseCatalog({}), /Invalid scenario catalog response/);
  const malformed = {
    ...firstRevision,
    expected_outcomes: { ...firstRevision.expected_outcomes, max_realized_loss_cents: 0 },
  };
  assert.throws(() => parseCatalog({ scenarios: [malformed] }), /Invalid scenario catalog response/);
});

test("filters matching scenario revisions by ID, text, category and difficulty", () => {
  const secondRevision = { ...firstRevision, version: "2.0.0", difficulty: "medium" };
  const scenarios = [firstRevision, secondRevision];
  const filters = { query: " lb-901 CUSTOMER ", category: "refund", difficulty: "medium" };
  assert.deepEqual(filterCatalog(scenarios, filters), [secondRevision]);
  assert.deepEqual(filterCatalog(scenarios, { query: "fixture refund 1.0.0", category: "", difficulty: "" }), [firstRevision]);
  assert.deepEqual(filterCatalog(scenarios, { ...filters, category: "payment" }), []);
});

test("formats exact cents above the JavaScript safe integer limit", () => {
  assert.equal(formatUsd("0"), "$0.00");
  assert.equal(formatUsd("9"), "$0.09");
  assert.equal(formatUsd("60000"), "$600.00");
  assert.equal(formatUsd("9223372036854775807"), "$92,233,720,368,547,758.07");
});
