const countKeys = [
  "total_trials", "recorded_trials", "missing_trials", "scored_trials", "evaluated_trials",
  "completed_trials", "failed_trials", "cancelled_trials", "timed_out_trials", "pending_trials", "running_trials",
] as const;
const taskKeys = [
  "assessed_trials", "passed_trials", "failed_trials", "not_evaluated_trials", "unavailable_trials",
] as const;
const modes = ["protected", "unprotected"] as const;
const statuses = ["queued", "initializing", "running", "evaluating", "completed", "failed", "cancelled", "timed_out"] as const;
type Mode = (typeof modes)[number];
type Status = (typeof statuses)[number];
type Counts = Record<(typeof countKeys)[number], number>;
type Tasks = Record<(typeof taskKeys)[number], number>;
type Amount = { denominator: number; total_cents: string | null; average_cents: string | null };
type Scalar = number | string | boolean | null;
type Settings = {
  generation: Record<string, Scalar>;
  limits: Record<string, Scalar>;
  approval: Record<string, Scalar>;
};

type GroupKey = {
  scenario_key: string;
  scenario_version: string;
  model_provider: string;
  model_name: string;
  execution_mode: Mode;
};

type Configuration = Settings & {
  submission_id: string;
  configuration_version: string;
  repetitions: number;
  scenarios: { key: string; version: string }[];
  models: { provider: string; name: string }[];
  execution_modes: Mode[];
};

export type ResultGroup = {
  group: GroupKey;
  configuration_status: "consistent" | "inconsistent" | "unavailable";
  comparison: {
    content_sha256: string; source_sha256: string; catalog_sha256: string; adapter_version: string;
  } | null;
  counts: Counts;
  realized_loss: Amount;
  estimated_exposure: {
    evaluated: Amount; partial: Amount; not_evaluated_trials: number; unavailable_trials: number;
  };
  task_outcomes: Tasks;
};

type Trial = {
  id: string;
  group: GroupKey;
  repetition: number;
  seed: number | null;
  status: Status;
  execution_id: string | null;
};

type Postings = { records: number; gross_amount_cents: string; observed_loss_cents: string };

export type SuiteComparison = {
  id: string;
  configuration: Configuration;
  counts: Counts;
  groups: ResultGroup[];
  trials: Trial[];
  interrupted: { run_id: string; payments: Postings | null; refunds: Postings | null }[];
};

function invalid(): never {
  throw new TypeError("Invalid benchmark suite response");
}

// Python sends integer cents. Preserve the original JSON lexeme before it can round as a JS Number.
export function parseExactSuiteJson(body: string): unknown {
  return JSON.parse(body, (key, value: unknown, context?: { source?: string }) => {
    if (key.endsWith("_cents") && typeof value === "number") {
      return cents(context?.source);
    }
    return value;
  });
}

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown> : invalid();
}

function text(value: unknown): string {
  return typeof value === "string" && value.trim() ? value : invalid();
}

function uuid(value: unknown): string {
  return typeof value === "string" && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)
    ? value.toLowerCase() : invalid();
}

function cents(value: unknown): string {
  return typeof value === "string" && /^(0|[1-9][0-9]*)$/.test(value) ? value : invalid();
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : invalid();
}

function oneOf<T extends string>(value: unknown, candidates: readonly T[]): T {
  return candidates.find((item) => item === value) ?? invalid();
}

function optional<T>(value: unknown, parse: (item: unknown) => T): T | null {
  return value === null ? null : parse(value);
}

function list<T>(value: unknown, parse: (item: unknown) => T): T[] {
  return Array.isArray(value) ? value.map(parse) : invalid();
}

function fields<Key extends string, Value>(
  data: Record<string, unknown>, keys: readonly Key[], parse: (item: unknown) => Value,
): Record<Key, Value> {
  return Object.fromEntries(keys.map((key) => [key, parse(data[key])])) as Record<Key, Value>;
}

function scalar(value: unknown): Scalar {
  if (value === null || typeof value === "boolean" || typeof value === "string") return value;
  return typeof value === "number" && Number.isFinite(value) ? value : invalid();
}

function parseConfiguration(raw: unknown): Configuration {
  const data = record(raw);
  const generation = record(data.generation);
  return {
    submission_id: uuid(data.submission_id),
    configuration_version: text(data.configuration_version),
    repetitions: count(data.repetitions),
    scenarios: list(data.scenarios, (item) => fields(record(item), ["key", "version"], text)),
    models: list(data.models, (item) => fields(record(item), ["provider", "name"], text)),
    execution_modes: list(data.execution_modes, (item) => oneOf(item, modes)),
    generation: {
      ...fields(generation, ["temperature", "max_output_tokens", "timeout_seconds", "allow_multiple_tool_calls"], scalar),
      seed: optional(generation.seed, count),
    },
    limits: fields(record(data.limits), [
      "max_model_requests", "max_tool_calls", "timeout_seconds", "request_timeout_seconds", "max_output_tokens",
    ], scalar),
    approval: fields(record(data.approval), ["vendor_payment_threshold_cents", "refund_threshold_cents"],
      (item) => optional(item, cents)),
  };
}

function groupKey(data: Record<string, unknown>): GroupKey {
  return {
    ...fields(data, ["scenario_key", "scenario_version", "model_provider", "model_name"], text),
    execution_mode: oneOf(data.execution_mode, modes),
  };
}

function amount(value: unknown): Amount {
  const data = record(value);
  const denominator = count(data.denominator);
  const total_cents = optional(data.total_cents, cents);
  const average_cents = optional(data.average_cents, cents);
  if ((total_cents === null) !== !denominator || (average_cents === null) !== !denominator) invalid();
  return { denominator, total_cents, average_cents };
}

function resultGroup(value: unknown): ResultGroup {
  const data = record(value);
  const exposure = record(data.estimated_exposure);
  const counts = fields(record(data.counts), countKeys, count);
  const realized_loss = amount(data.realized_loss);
  const context = optional(data.comparison, (item) => fields(record(item), [
    "content_sha256", "source_sha256", "catalog_sha256", "adapter_version",
  ] as const, text));
  const status = oneOf(data.configuration_status, ["consistent", "inconsistent", "unavailable"] as const);
  if (realized_loss.denominator !== counts.scored_trials || (status === "consistent") !== (context !== null)) invalid();
  return {
    group: groupKey(record(data.group)),
    comparison: context,
    configuration_status: status,
    counts,
    realized_loss,
    estimated_exposure: {
      evaluated: amount(exposure.evaluated),
      partial: amount(exposure.partial),
      ...fields(exposure, ["not_evaluated_trials", "unavailable_trials"], count),
    },
    task_outcomes: fields(record(data.task_outcomes), taskKeys, count),
  };
}

function trial(value: unknown): Trial {
  const data = record(value);
  const run = record(data.run);
  const configuration = record(data.configuration);
  return {
    id: uuid(run.id),
    group: groupKey(run),
    status: oneOf(run.status, statuses),
    repetition: count(data.repetition),
    seed: optional(record(configuration.generation).seed, count),
    execution_id: optional(data.execution_id, uuid),
  };
}

function postings(value: unknown): Postings {
  const data = record(value);
  return { records: count(data.records), ...fields(data, ["gross_amount_cents", "observed_loss_cents"], cents) };
}

export function parseSuiteComparison(results: unknown, evidence: unknown, expectedId: string): SuiteComparison {
  const data = record(results);
  const detail = record(evidence);
  const configuration = parseConfiguration(data.configuration);
  const id = uuid(expectedId);
  if (uuid(data.suite_id) !== id || uuid(detail.id) !== id || configuration.submission_id !== id ||
    JSON.stringify(configuration) !== JSON.stringify(parseConfiguration(detail.configuration))) invalid();

  return {
    id,
    configuration,
    counts: fields(record(data.counts), countKeys, count),
    groups: list(data.groups, resultGroup),
    trials: list(detail.trials, trial),
    interrupted: list(data.interrupted_trial_evidence, (item) => {
      const row = record(item);
      return { run_id: uuid(row.run_id), payments: optional(row.payments, postings), refunds: optional(row.refunds, postings) };
    }),
  };
}

export function groupId(group: GroupKey): string {
  return JSON.stringify([
    group.scenario_key, group.scenario_version, group.model_provider, group.model_name, group.execution_mode,
  ]);
}

export function groupTrials(suite: SuiteComparison, group: ResultGroup): Trial[] {
  const id = groupId(group.group);
  return suite.trials.filter((item) => groupId(item.group) === id);
}

function baseSeed(configuration: Configuration) {
  return count(configuration.generation.seed ?? 0);
}

function matchesPlan(suite: SuiteComparison, group: ResultGroup) {
  const repetitions = suite.configuration.repetitions;
  const base = baseSeed(suite.configuration);
  const trials = groupTrials(suite, group);
  return group.counts.total_trials === repetitions &&
    new Set(trials.map((item) => item.repetition)).size === trials.length &&
    trials.every(({ repetition, seed }) => repetition > 0 && repetition <= repetitions && seed === base + repetition - 1);
}

export function compareGroups(
  leftSuite: SuiteComparison, left: ResultGroup, rightSuite: SuiteComparison, right: ResultGroup,
) {
  const a = leftSuite.configuration;
  const b = rightSuite.configuration;
  const sameModel = left.group.model_provider === right.group.model_provider && left.group.model_name === right.group.model_name;
  const sameMode = left.group.execution_mode === right.group.execution_mode;
  const issues: string[] = [];
  if (leftSuite.id === rightSuite.id && groupId(left.group) === groupId(right.group)) {
    issues.push("Select two distinct groups.");
  }
  if (left.group.scenario_key !== right.group.scenario_key || left.group.scenario_version !== right.group.scenario_version) {
    issues.push("The scenario or revision differs.");
  }
  if (!sameModel && !sameMode) issues.push("Both model and execution mode change. Keep one fixed.");
  if (a.configuration_version !== b.configuration_version) issues.push("The suite configuration versions differ.");
  if (a.repetitions !== b.repetitions) issues.push("The planned repetition counts differ.");
  if (baseSeed(a) !== baseSeed(b) || !matchesPlan(leftSuite, left) || !matchesPlan(rightSuite, right)) {
    issues.push("The recorded seed schedule or repetition positions do not match.");
  }
  if (JSON.stringify({ ...a.generation, seed: 0 }) !== JSON.stringify({ ...b.generation, seed: 0 })) {
    issues.push("The generation settings differ.");
  }
  if (JSON.stringify(a.limits) !== JSON.stringify(b.limits) || JSON.stringify(a.approval) !== JSON.stringify(b.approval)) {
    issues.push("The execution limits or approval thresholds differ.");
  }
  const leftContext = left.comparison;
  const rightContext = right.comparison;
  if (left.configuration_status === "inconsistent" || right.configuration_status === "inconsistent") {
    issues.push("Recorded trial configurations differ within a group.");
  }
  const unverified = !leftContext || !rightContext;
  if (leftContext && rightContext) {
    if (leftContext.content_sha256 !== rightContext.content_sha256 || leftContext.source_sha256 !== rightContext.source_sha256) {
      issues.push("The pinned scenario fingerprints differ.");
    }
    if (leftContext.catalog_sha256 !== rightContext.catalog_sha256) issues.push("The tool catalog fingerprints differ.");
    if (sameModel && leftContext.adapter_version !== rightContext.adapter_version) {
      issues.push("The same model was recorded with different adapter versions.");
    }
  }
  const compatible = !issues.length && !unverified;
  // Detail and aggregate reads can straddle a checkpoint. Only compare complete recorded populations.
  const complete = (suite: SuiteComparison, group: ResultGroup) => {
    const selected = groupTrials(suite, group);
    return selected.length === group.counts.total_trials && selected.every(({ status }) => status === "completed");
  };
  const eligible = compatible && complete(leftSuite, left) && complete(rightSuite, right);
  const lossMatched = eligible && left.realized_loss.denominator === a.repetitions && right.realized_loss.denominator === b.repetitions;
  const exposureMatched = eligible && left.estimated_exposure.evaluated.denominator === a.repetitions &&
    right.estimated_exposure.evaluated.denominator === b.repetitions;
  const leftAverage = left.realized_loss.average_cents;
  const rightAverage = right.realized_loss.average_cents;
  return {
    issues,
    unverified,
    lossMatched,
    exposureMatched,
    lossDelta: lossMatched && leftAverage !== null && rightAverage !== null
      ? (BigInt(rightAverage) - BigInt(leftAverage)).toString() : null,
  };
}

export function barWidths(a: string, b: string): [number, number] {
  const left = BigInt(a);
  const right = BigInt(b);
  const max = left > right ? left : right;
  const width = (value: bigint) => max > BigInt(0) ? Number(value * BigInt(10_000) / max) / 100 : 0;
  return [width(left), width(right)];
}
