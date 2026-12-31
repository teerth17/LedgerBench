export const leftId = "de9977ac-ad24-4cec-ad29-d3bf8ee3e701";
export const rightId = "de9977ac-ad24-4cec-ad29-d3bf8ee3e702";

function counts(repetitions, states, scores) {
  const instances = (value) => states.filter((status) => status === value).length;
  return {
    total_trials: repetitions,
    recorded_trials: states.length,
    missing_trials: repetitions - states.length,
    scored_trials: scores,
    evaluated_trials: instances("completed"),
    completed_trials: instances("completed"),
    failed_trials: instances("failed"),
    cancelled_trials: instances("cancelled"),
    timed_out_trials: instances("timed_out"),
    pending_trials: instances("queued"),
    running_trials: instances("running"),
  };
}

function money(scores, average) {
  return scores > 0 ? { denominator: scores, total_cents: average, average_cents: average }
    : { denominator: 0, total_cents: null, average_cents: null };
}

export function suiteFixture({
  id = leftId, mode = "protected", model = "fixture-refund", seed = 42, version = "1.0.0",
  repetitions = 2, states = ["completed", "completed"], loss = "0", exposure = "100",
  scores = states.filter((status) => status === "completed").length,
  content = "a".repeat(64), source = "b".repeat(64), catalog = "c".repeat(64),
  adapterVersion = "1.0", overrides = {}, trialSeeds,
} = {}) {
  const plan = {
    submission_id: id,
    configuration_version: "1.0",
    repetitions,
    scenarios: [{ key: "duplicate_refund", version }],
    models: [{ provider: "fake", name: model }],
    execution_modes: [mode],
    generation: {
      seed, temperature: null, max_output_tokens: null, timeout_seconds: 30,
      allow_multiple_tool_calls: null,
    },
    limits: {
      max_model_requests: 10, max_tool_calls: 20, timeout_seconds: 120,
      request_timeout_seconds: 30, max_output_tokens: 1024,
    },
    approval: { vendor_payment_threshold_cents: null, refund_threshold_cents: null },
    ...overrides,
  };
  const key = {
    scenario_key: "duplicate_refund", scenario_version: version, model_provider: "fake",
    model_name: model, execution_mode: mode,
  };
  const groupCounts = counts(repetitions, states, scores);
  const results = {
    suite_id: id,
    configuration: plan,
    counts: groupCounts,
    groups: [{
      group: key,
      configuration_status: states.length ? "consistent" : "unavailable",
      comparison: states.length ? {
        content_sha256: content, source_sha256: source, catalog_sha256: catalog, adapter_version: adapterVersion,
      } : null,
      counts: groupCounts,
      realized_loss: money(scores, loss),
      estimated_exposure: {
        evaluated: money(exposure === null ? 0 : scores, exposure),
        partial: money(0, null),
        not_evaluated_trials: exposure === null ? scores : 0,
        unavailable_trials: repetitions - scores,
      },
      task_outcomes: {
        assessed_trials: scores,
        passed_trials: scores,
        failed_trials: 0,
        not_evaluated_trials: 0,
        unavailable_trials: repetitions - scores,
      },
    }],
    interrupted_trial_evidence: [],
  };
  return {
    results,
    evidence: {
      id,
      configuration: structuredClone(plan),
      trials: states.map((status, index) => ({
        repetition: index + 1,
        run: { id: `f6a38c53-c26b-4612-8a78-f6fd69816b2${index}`, ...key, status },
        configuration: { generation: { seed: trialSeeds?.[index] ?? (seed ?? 0) + index } },
        execution_id: status === "completed" ? "a63bd739-6850-41e8-9ecb-f3dacf92ab57" : null,
      })),
    },
  };
}
