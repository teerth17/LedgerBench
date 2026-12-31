import assert from "node:assert/strict";
import test from "node:test";
import {
  barWidths, compareGroups, groupTrials, parseExactSuiteJson, parseSuiteComparison,
} from "../src/components/comparisons/contracts.ts";
import { leftId, rightId, suiteFixture } from "./fixtures/comparison-suites.mjs";

function parsed(fixture) {
  return parseSuiteComparison(fixture.results, fixture.evidence, fixture.results.suite_id);
}

const baseline = parsed(suiteFixture());

function compare(right) {
  return compareGroups(baseline, baseline.groups[0], right, right.groups[0]);
}

test("mode and model comparisons retain their score populations and signed loss delta", () => {
  const unprotected = parsed(suiteFixture({ id: rightId, mode: "unprotected", loss: "14900" }));
  assert.deepEqual(compare(unprotected), {
    issues: [], unverified: false, lossMatched: true, exposureMatched: true, lossDelta: "14900",
  });
  assert.equal(compareGroups(unprotected, unprotected.groups[0], baseline, baseline.groups[0]).lossDelta, "-14900");
  const otherModel = parsed(suiteFixture({ id: rightId, model: "fixture-inactive", adapterVersion: "2.0" }));
  assert.equal(compare(otherModel).lossDelta, "0");
  assert.deepEqual(groupTrials(unprotected, unprotected.groups[0]).map((row) => row.seed), [42, 43]);
  assert.ok(groupTrials(unprotected, unprotected.groups[0]).every((row) => row.execution_id));
});

test("reports incompatible axes, revisions, pinning, seed schedules and settings without a delta", () => {
  const changedLimits = suiteFixture().results.configuration.limits;
  for (const [different, expected] of [
    [{ mode: "unprotected", model: "fixture-inactive" }, /Both model and execution mode/],
    [{ version: "2.0.0" }, /scenario or revision/],
    [{ content: "d".repeat(64) }, /scenario fingerprints/],
    [{ source: "d".repeat(64) }, /scenario fingerprints/],
    [{ catalog: "d".repeat(64) }, /catalog fingerprints/],
    [{ adapterVersion: "2.0" }, /adapter versions/],
    [{ repetitions: 3 }, /repetition counts/],
    [{ seed: 50 }, /seed schedule/],
    [{ trialSeeds: [42, 44] }, /seed schedule/],
    [{ overrides: { limits: { ...changedLimits, timeout_seconds: 60 } } }, /execution limits/],
    [{ overrides: { approval: { vendor_payment_threshold_cents: "10", refund_threshold_cents: null } } }, /approval thresholds/],
    [{ overrides: { generation: { ...suiteFixture().results.configuration.generation, temperature: 0.5 } } }, /generation settings/],
  ]) {
    const result = compare(parsed(suiteFixture({ id: rightId, ...different })));
    assert.match(result.issues.join(" "), expected);
    assert.equal(result.lossDelta, null);
    assert.equal(result.lossMatched, false);
    assert.equal(result.exposureMatched, false);
  }
  assert.match(compare(baseline).issues.join(" "), /distinct groups/);
});

test("keeps partial and interrupted observations visible while withholding comparisons", () => {
  const partial = parsed(suiteFixture({
    id: rightId, mode: "unprotected", states: ["completed", "failed"], scores: 1, loss: "14900",
  }));
  const group = partial.groups[0];
  assert.equal(group.counts.failed_trials, 1);
  assert.equal(group.realized_loss.denominator, 1);
  assert.equal(group.realized_loss.average_cents, "14900");
  assert.equal(compare(partial).issues.length, 0);
  assert.equal(compare(partial).lossDelta, null);
  assert.equal(compare(partial).lossMatched, false);

  const active = parsed(suiteFixture({ id: rightId, states: ["queued"], loss: "0" }));
  assert.equal(active.groups[0].counts.missing_trials, 1);
  assert.equal(active.groups[0].realized_loss.average_cents, null);
  assert.equal(compare(active).lossDelta, null);
  const missingExposure = parsed(suiteFixture({ id: rightId, exposure: null }));
  assert.equal(compare(missingExposure).lossMatched, true);
  assert.equal(compare(missingExposure).exposureMatched, false);
});

test("an empty planned cohort keeps metrics unavailable and compatibility unverified", () => {
  const empty = parsed(suiteFixture({ id: rightId, states: [] }));
  assert.deepEqual(empty.trials, []);
  assert.deepEqual(empty.groups[0].realized_loss, { denominator: 0, total_cents: null, average_cents: null });
  assert.equal(empty.groups[0].counts.missing_trials, 2);
  assert.equal(compare(empty).unverified, true);
  assert.equal(compare(empty).lossDelta, null);
});

test("preserves large integer cents from the actual JSON token and generates bounded chart positions", () => {
  const value = parseExactSuiteJson('{"total_cents":90071992547409937,"average_cents":0,"not_money":2}');
  assert.deepEqual(value, { total_cents: "90071992547409937", average_cents: "0", not_money: 2 });
  assert.deepEqual(barWidths("90071992547409937", "0"), [100, 0]);
  assert.deepEqual(barWidths("1", "3"), [33.33, 100]);
  assert.deepEqual(barWidths("0", "0"), [0, 0]);
  const large = parsed(suiteFixture({ id: rightId, loss: value.total_cents }));
  assert.equal(compare(large).lossDelta, value.total_cents);
});

test("validates that trial evidence and aggregation identify the same suite and configuration", () => {
  const fixture = suiteFixture();
  fixture.evidence.configuration.repetitions += 1;
  assert.throws(() => parsed(fixture));
  const wrong = suiteFixture({ id: rightId });
  assert.throws(() => parseSuiteComparison(fixture.results, wrong.evidence, leftId));
  fixture.results.groups[0].realized_loss.average_cents = null;
  fixture.evidence.configuration.repetitions = fixture.results.configuration.repetitions;
  assert.throws(() => parsed(fixture));
});
