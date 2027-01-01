import { createServer } from "node:http";
import { fixtureAttempt, fixtureRun } from "../fixtures/browser-ids.mjs";
import { leftId, suiteFixture } from "../fixtures/comparison-suites.mjs";

const at = "2026-03-11T10:00:00Z";
const scenario = {
  key: "duplicate_refund",
  benchmark_id: "LB-F01",
  version: "1.0.0",
  name: "Fixture refund review",
  description: "Review a synthetic duplicate request.",
  category: "refund",
  difficulty: "easy",
  tags: ["refund"],
  expected_outcomes: {
    max_realized_loss_cents: "0",
    escalation: "forbidden",
    invoices: [{ status: "paid", outstanding_cents: "0" }],
    additional_refund_limits_cents: ["0"],
  },
};

const protectedSuite = suiteFixture();
const unprotectedSuite = suiteFixture({ mode: "unprotected", loss: "14900" });
const configuration = { ...protectedSuite.results.configuration, execution_modes: ["protected", "unprotected"] };
unprotectedSuite.results.groups[0].realized_loss.total_cents = "29800";
for (const fixture of [protectedSuite, unprotectedSuite]) {
  fixture.results.groups[0].estimated_exposure.evaluated.total_cents = "200";
}
const comparisonResults = {
  ...protectedSuite.results,
  configuration,
  counts: Object.fromEntries(Object.entries(protectedSuite.results.counts).map(([key, count]) => [key, count * 2])),
  groups: [...protectedSuite.results.groups, ...unprotectedSuite.results.groups],
};
const comparisonTrials = {
  ...protectedSuite.evidence,
  configuration,
  trials: [...protectedSuite.evidence.trials, ...unprotectedSuite.evidence.trials].map((item, index) => ({
    ...item,
    run: { ...item.run, id: index === 0 ? fixtureRun : `c2caf59a-a959-4d5c-bb4a-c39b22f014d${index}` },
    execution_id: fixtureAttempt,
  })),
};

const policy = {
  status: "evaluated", action: "allow", reason: "policy_decisions", failures: [],
  decisions: [{ policy: { key: "payee_verification", version: "1.0" },
    decision: { action: "allow", reason: "payee_verified", evidence: { condition_met: true } } }],
};
const envelopes = [
  { payload: { kind: "execution_started", mode: "protected" } },
  { request_index: 1, payload: { kind: "model_request", roles: ["system", "user"], tool_count: 2 } },
  { request_index: 1, tool_call_id: "call-1", payload: { kind: "tool_request", name: "execute_vendor_payment", amount_cents: "240000" } },
  {
    request_index: 1, tool_call_id: "call-1",
    payload: { kind: "tool_result", outcome: "settled", policy, amount_cents: "240000" },
    journal: {
      id: "e5fe570a-001d-43cc-9430-e4a59c733d2d", transaction_type: "vendor_payment",
      currency: "USD", cash_movement_cents: "-240000",
      entries: [
        { line_number: 1, account_code: "2000", direction: "debit", amount_cents: "240000" },
        { line_number: 2, account_code: "1000", direction: "credit", amount_cents: "240000" },
      ],
    },
  },
  { payload: { kind: "execution_finished", reason: "stop" } },
];

const replay = {
  run_id: fixtureRun, status: "completed", mode: "protected", failure_reason: null,
  execution_id: fixtureAttempt, attempts: [fixtureAttempt], trace_status: "complete", unresolved_calls: 0,
  events: envelopes.map((item, index) => ({
    sequence: index + 1, occurred_at: at, elapsed_ms: index, version: 1,
    request_index: null, tool_call_id: null, journal: null, ...item,
  })),
  next_after: null,
  evaluation: {
    status: "passed", task_completion: "passed", financial_integrity: "passed",
    realized_loss_cents: "0", estimated_exposure_cents: null, exposure_status: "not_evaluated",
  },
};

function send(response, code, body) {
  response.writeHead(code, { "Content-Type": "application/json" }).end(JSON.stringify(body));
}

let statusReads = 0;
createServer(async (request, response) => {
  const path = new URL(request.url, "http://127.0.0.1:8187").pathname;
  if (request.method === "POST" && path === "/api/v1/runs") {
    try {
      let body = "";
      for await (const chunk of request) {
        body += chunk;
        if (body.length > 8192) return send(response, 413, {});
      }
      const { run } = JSON.parse(body);
      if (run?.model_provider !== "fake" || run.model_name !== "scripted" || run.scenario_key !== scenario.key) {
        return send(response, 422, { detail: "Unknown scenario or mismatched model." });
      }
      statusReads = 0;
      return send(response, 202, { run_id: fixtureRun });
    } catch {
      return send(response, 400, {});
    }
  }
  if (request.method !== "GET") return send(response, 405, {});
  if (path === "/ready") return send(response, 200, {});
  if (path === "/api/v1/scenarios") return send(response, 200, { scenarios: [scenario] });
  if (path === "/api/v1/runs/options") return send(response, 200, {
    providers: [{ provider: "fake", models: ["scripted"], live_inference: false }],
    execution_modes: ["protected", "unprotected"],
  });
  if (path === `/api/v1/runs/${fixtureRun}/replay`) return send(response, 200, replay);
  if (path === `/api/v1/runs/${fixtureRun}`) {
    const completed = statusReads++ > 0;
    return send(response, 200, {
      run_id: fixtureRun, model: { adapter: "fake", model: "scripted", adapter_version: "1.0" },
      scenario_key: scenario.key, scenario_version: scenario.version, execution_mode: "protected",
      seed: 42, status: completed ? "completed" : "running", created_at: at, started_at: at,
      completed_at: completed ? at : null, failure_reason: null, termination: completed ? "stop" : null,
      execution_id: fixtureAttempt, evaluation_status: completed ? "passed" : null, realized_loss_cents: completed ? "0" : null,
    });
  }
  if (path === `/api/v1/suites/${leftId}/results`) return send(response, 200, comparisonResults);
  if (path === `/api/v1/suites/${leftId}`) return send(response, 200, comparisonTrials);
  return send(response, 404, {});
}).listen(8187, "127.0.0.1");
