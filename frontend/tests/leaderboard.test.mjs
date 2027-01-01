import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { readPublishedBoards } from "../src/components/leaderboard/published-results.ts";

function fixture() {
  return JSON.parse(readFileSync(new URL("./fixtures/published-rankings.json", import.meta.url), "utf-8"));
}

test("ranks compatible and fully scored models by exact loss, with stable shared places", () => {
  const data = fixture();
  data.cohorts[0].groups.reverse();
  const [board] = readPublishedBoards(data, "fixture");
  assert.deepEqual(board.rankings.protected.map(({ group, rank }) => [group.model_name, rank]), [
    ["alpha", 1], ["beta", 1], ["gamma", 3],
  ]);
  assert.deepEqual(board.rankings.unprotected.map(({ group, rank }) => [group.model_name, rank]), [["delta", 1]]);
  assert.equal(board.excluded, 2);
  assert.equal(board.rankings.protected[0].counts.scored_trials, 2);
});

test("large loss values are ordered exactly and ties are stable regardless of input order", () => {
  const data = fixture();
  const [beta, alpha, gamma] = data.cohorts[0].groups;
  beta.realized_loss.total_cents = "9007199254740993";
  alpha.realized_loss.total_cents = "9007199254740992";
  gamma.realized_loss.total_cents = "9007199254740994";
  const [board] = readPublishedBoards(data, "fixture");
  assert.deepEqual(board.rankings.protected.map(({ group, rank }) => [group.model_name, rank]), [
    ["alpha", 1], ["beta", 2], ["gamma", 3],
  ]);
});

test("excludes absent scores, invalid denominators, and changed seed, revision, or settings", () => {
  const mutations = [
    (row) => { row.realized_loss.total_cents = null; },
    (row) => { row.realized_loss.denominator = 1; },
    (row) => { row.comparison = null; },
    (row) => { row.comparison.seeds = [50, 51]; },
    (row) => { row.comparison.configuration_sha256 = "f".repeat(64); },
    (row) => { row.group.scenario_version = "2.0.0"; },
    (row) => { row.task_outcomes.unavailable_trials = 1; },
  ];
  for (const mutate of mutations) {
    const data = fixture();
    mutate(data.cohorts[0].groups[0]);
    assert.equal(readPublishedBoards(data, "fixture")[0].excluded, 3);
  }
});

test("the public reader rejects test artifacts and drops unapproved fields", () => {
  const data = fixture();
  assert.throws(() => readPublishedBoards(data, "published"));
  data.audience = "published";
  data.cohorts[0].groups[0].group.model_provider = "fake";
  data.cohorts[0].groups[1].private_payload = "internal fixture marker";
  const [board] = readPublishedBoards(data, "published");
  assert.ok(!JSON.stringify(board).includes("internal fixture marker"));
  assert.ok(!board.rankings.protected.some(({ group }) => group.model_provider === "fake"));
  assert.throws(() => readPublishedBoards(data, "fixture"));
});

test("empty snapshots are valid and duplicate publication entries fail closed", () => {
  assert.deepEqual(readPublishedBoards({ schema_version: "1.0", audience: "published", cohorts: [] }, "published"), []);
  const data = fixture();
  const [, empty] = readPublishedBoards(data, "fixture");
  assert.deepEqual(empty.rankings, { protected: [], unprotected: [] });
  data.cohorts[0].groups.push(data.cohorts[0].groups[0]);
  assert.throws(() => readPublishedBoards(data, "fixture"));
});
