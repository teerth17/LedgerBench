import assert from "node:assert/strict";
import test from "node:test";
import {
  backendErrors,
  buildRunRequest,
  isTerminal,
  parseRunOptions,
  parseRunProgress,
  runIdFromResponse,
  watchRun,
} from "../src/components/benchmarks/contracts.ts";

const scenarios = [
  { key: "duplicate_refund", version: "1.0.0" },
  { key: "duplicate_refund", version: "1.1.0" },
];
const options = parseRunOptions({
  providers: [
    { provider: "fake", models: ["scripted"], live_inference: false },
    { provider: "openrouter", models: [], live_inference: true },
  ],
  execution_modes: ["protected", "unprotected"],
});

function form(overrides = {}) {
  const data = new FormData();
  for (const [key, value] of Object.entries({
    scenario: "duplicate_refund", revision: "1.0.0", provider: "fake", model: "scripted",
    mode: "protected", seed: "42", ...overrides,
  })) data.set(key, value);
  return data;
}

test("builds an exact offline run configuration and validates catalog choices and bounds", () => {
  assert.deepEqual(buildRunRequest(form({
    revision: "1.1.0", temperature: "0.5", max_output_tokens: "1024", max_tool_calls: "0", timeout_seconds: "120",
  }), scenarios, options), {
    run: {
      scenario_key: "duplicate_refund", scenario_version: "1.1.0", model_provider: "fake",
      model_name: "scripted", execution_mode: "protected",
    },
    generation: { seed: 42, temperature: 0.5 },
    limits: { max_output_tokens: 1024, max_tool_calls: 0, timeout_seconds: 120 },
  });
  for (const [field, value] of [
    ["scenario", "unknown"], ["revision", "latest"], ["provider", "unknown"], ["mode", "invalid"],
    ["model", "unknown"], ["seed", "2147483648"], ["seed", "0.5"], ["temperature", "3"],
    ["max_output_tokens", "0"], ["timeout_seconds", "3601"], ["max_model_requests", "513"],
    ["max_tool_calls", "-1"], ["request_timeout_seconds", "601"],
  ]) assert.throws(() => buildRunRequest(form({ [field]: value }), scenarios, options));
});

test("requires explicit live consent and preserves the selected model ID", () => {
  const live = { provider: "openrouter", model: "example/model:free", mode: "unprotected", seed: "" };
  assert.throws(() => buildRunRequest(form(live), scenarios, options), /live inference/);
  const payload = buildRunRequest(form({ ...live, confirmLive: "on" }), scenarios, options);
  assert.equal(payload.run.model_name, live.model);
  assert.equal(payload.run.execution_mode, live.mode);
  assert.equal(payload.generation.seed, null);
});

const runId = "c20bfe21-bbe4-4504-9689-c845e0ed9ec1";
function progress(status, loss = null) {
  return parseRunProgress({
    run_id: runId, status, scenario_key: "duplicate_refund", scenario_version: "1.0.0",
    model: { adapter: "fake", model: "scripted", adapter_version: "1.0", private: "omitted" },
    execution_mode: "protected", seed: 0, created_at: "2026-03-11T00:00:00Z",
    started_at: null, completed_at: null, failure_reason: null, termination: null,
    evaluation_status: null, realized_loss_cents: loss, private: "omitted",
  });
}

test("validates persisted status without replacing unavailable loss with zero", () => {
  assert.equal(runIdFromResponse({ run_id: runId }), runId);
  assert.throws(() => runIdFromResponse({ run_id: "../../runs" }));
  assert.equal(progress("failed").realized_loss_cents, null);
  assert.equal(progress("completed", "0").realized_loss_cents, "0");
  assert.equal(progress("completed", "900719925474099300").realized_loss_cents, "900719925474099300");
  assert.equal(progress("completed").model.private, undefined);
  assert.throws(() => progress("completed", 0));
  for (const state of ["completed", "failed", "cancelled", "timed_out"]) assert.equal(isTerminal(state), true);
});

test("shows backend validation details without forwarding submitted inputs or raw errors", () => {
  assert.deepEqual(backendErrors({ detail: "Unknown scenario or mismatched model." }), ["Unknown scenario or mismatched model."]);
  assert.deepEqual(backendErrors({ detail: [{ loc: ["body", "generation", "seed"], msg: "Invalid seed.", input: "private", ctx: {} }] }), ["generation.seed: Invalid seed."]);
  assert.deepEqual(backendErrors({ detail: "Database connection string" }), []);
});

test("polls on a bounded interval and stops on terminal status", async (context) => {
  context.mock.timers.enable({ apis: ["setTimeout"] });
  const statuses = ["queued", "running", "completed"];
  const reports = [];
  const stop = watchRun(async () => progress(statuses.shift()), (result) => reports.push(result.status), assert.fail);
  await Promise.resolve();
  assert.deepEqual(reports, ["queued"]);
  context.mock.timers.tick(1999);
  await Promise.resolve();
  assert.deepEqual(reports, ["queued"]);
  context.mock.timers.tick(1);
  await Promise.resolve();
  assert.deepEqual(reports, ["queued", "running"]);
  context.mock.timers.tick(2000);
  await Promise.resolve();
  context.mock.timers.tick(5000);
  assert.deepEqual(reports, ["queued", "running", "completed"]);
  assert.equal(statuses.length, 0);
  stop();
});

test("a failed status read stops polling and disposal aborts an in-flight read", async (context) => {
  context.mock.timers.enable({ apis: ["setTimeout"] });
  let errors = 0;
  const stop = watchRun(async () => { throw new Error("offline"); }, assert.fail, () => { errors += 1; });
  await Promise.resolve();
  context.mock.timers.tick(10_000);
  await Promise.resolve();
  assert.equal(errors, 1);
  stop();

  let inflight;
  let respond;
  const dispose = watchRun((signal) => {
    inflight = signal;
    return new Promise((resolve) => { respond = resolve; });
  }, assert.fail, assert.fail);
  dispose();
  assert.equal(inflight.aborted, true);
  respond(progress("running"));
  await Promise.resolve();
});
