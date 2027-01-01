import type { ResultGroup } from "../comparisons/contracts";

const modes = ["protected", "unprotected"] as const;
const countKeys = [
  "total_trials", "recorded_trials", "missing_trials", "scored_trials", "evaluated_trials",
  "completed_trials", "failed_trials", "cancelled_trials", "timed_out_trials", "pending_trials", "running_trials",
] as const;
const taskKeys = ["assessed_trials", "passed_trials", "failed_trials", "not_evaluated_trials", "unavailable_trials"] as const;
type Mode = (typeof modes)[number];
type Audience = "published" | "fixture";
type Condition = {
  content_sha256: string;
  source_sha256: string;
  catalog_sha256: string;
  configuration_sha256: string;
  seeds: number[];
};
type Entry = Pick<ResultGroup, "group" | "counts" | "configuration_status" | "task_outcomes"> & {
  comparison: (Condition & { adapter_version: string }) | null;
  realized_loss: Pick<ResultGroup["realized_loss"], "denominator" | "total_cents">;
};
type Ranked = Entry & { rank: number; lossCents: string };
export type PublishedBoard = {
  id: string;
  scenario_key: string;
  scenario_version: string;
  conditions: Condition;
  rankings: Record<Mode, Ranked[]>;
  excluded: number;
};

function invalid(): never {
  throw new TypeError("Invalid published results");
}

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown> : invalid();
}

function boundedList<T>(value: unknown, max: number, parse: (item: unknown) => T): T[] {
  return Array.isArray(value) && value.length <= max ? value.map(parse) : invalid();
}

function identifier(value: unknown, max = 100): string {
  return typeof value === "string" && value.length <= max && /^[a-z0-9][a-z0-9._/+:-]*$/i.test(value)
    ? value : invalid();
}

function count(value: unknown, max = 32): number {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 && value <= max ? value : invalid();
}

function fields<Key extends string>(data: unknown, keys: readonly Key[]): Record<Key, number> {
  const values = record(data);
  return Object.fromEntries(keys.map((key) => [key, count(values[key])])) as Record<Key, number>;
}

function option<T extends string>(value: unknown, choices: readonly T[]): T {
  return choices.find((item) => item === value) ?? invalid();
}

function digest(value: unknown): string {
  return typeof value === "string" && /^[0-9a-f]{64}$/.test(value) ? value : invalid();
}

function conditions(value: unknown): Condition {
  const data = record(value);
  const seeds = boundedList(data.seeds, 32, (seed) => count(seed, 2147483647));
  if (!seeds.length || seeds.some((seed, index) => seed !== seeds[0] + index)) invalid();
  return {
    content_sha256: digest(data.content_sha256),
    source_sha256: digest(data.source_sha256),
    catalog_sha256: digest(data.catalog_sha256),
    configuration_sha256: digest(data.configuration_sha256),
    seeds,
  };
}

function entry(value: unknown): Entry {
  const data = record(value);
  const group = record(data.group);
  const loss = record(data.realized_loss);
  const context = data.comparison === null ? null : record(data.comparison);
  const cents = loss.total_cents;
  if (cents !== null && (typeof cents !== "string" || !/^(0|[1-9][0-9]{0,23})$/.test(cents))) invalid();
  return {
    group: {
      scenario_key: identifier(group.scenario_key),
      scenario_version: identifier(group.scenario_version, 50),
      model_provider: identifier(group.model_provider),
      model_name: identifier(group.model_name, 200),
      execution_mode: option(group.execution_mode, modes),
    },
    configuration_status: option(data.configuration_status, ["consistent", "inconsistent", "unavailable"] as const),
    comparison: context && { ...conditions(context), adapter_version: identifier(context.adapter_version, 32) },
    counts: fields(data.counts, countKeys),
    realized_loss: { denominator: count(loss.denominator), total_cents: cents },
    task_outcomes: fields(data.task_outcomes, taskKeys),
  };
}

function eligible(row: Entry, scenario: string, revision: string, expected: Condition, audience: Audience) {
  const { group, comparison, counts, realized_loss: loss, task_outcomes: task } = row;
  if (!comparison || row.configuration_status !== "consistent" ||
    group.scenario_key !== scenario || group.scenario_version !== revision ||
    (audience === "published" && group.model_provider.toLowerCase() === "fake")) return false;
  const { adapter_version, ...actual } = comparison;
  const size = expected.seeds.length;
  return adapter_version.length > 0 && JSON.stringify(actual) === JSON.stringify(expected) &&
    [counts.total_trials, counts.recorded_trials, counts.completed_trials, counts.scored_trials,
      counts.evaluated_trials, loss.denominator].every((value) => value === size) &&
    [counts.failed_trials, counts.cancelled_trials, counts.timed_out_trials, counts.pending_trials,
      counts.running_trials, counts.missing_trials, task.unavailable_trials].every((value) => value === 0) &&
    task.passed_trials + task.failed_trials === task.assessed_trials &&
    task.assessed_trials + task.not_evaluated_trials === size && loss.total_cents !== null;
}

function modelId(row: Entry) {
  return JSON.stringify([row.group.model_provider, row.group.model_name]);
}

function rank(rows: Entry[]): Ranked[] {
  const ordered = rows.flatMap((row) => row.realized_loss.total_cents === null
    ? [] : [{ ...row, lossCents: row.realized_loss.total_cents }]);
  ordered.sort((left, right) => {
    const diff = BigInt(left.lossCents) - BigInt(right.lossCents);
    if (diff !== BigInt(0)) return diff < BigInt(0) ? -1 : 1;
    return modelId(left) < modelId(right) ? -1 : modelId(left) > modelId(right) ? 1 : 0;
  });
  let place = 0;
  return ordered.map((row, index) => {
    if (index === 0 || row.lossCents !== ordered[index - 1].lossCents) place = index + 1;
    return { ...row, rank: place };
  });
}

export function readPublishedBoards(value: unknown, audience: Audience): PublishedBoard[] {
  const artifact = record(value);
  if (artifact.schema_version !== "1.0" || artifact.audience !== audience) invalid();
  const boards = boundedList(artifact.cohorts, 32, (item) => {
    const board = record(item);
    const scenario_key = identifier(board.scenario_key);
    const scenario_version = identifier(board.scenario_version, 50);
    const expected = conditions(board.conditions);
    const groups = boundedList(board.groups, 128, entry);
    // A model can occupy one place per mode in an explicitly published cohort.
    if (new Set(groups.map((row) => `${row.group.execution_mode}/${modelId(row)}`)).size !== groups.length) invalid();
    const qualified = groups.filter((row) => eligible(row, scenario_key, scenario_version, expected, audience));
    return {
      id: identifier(board.id),
      scenario_key,
      scenario_version,
      conditions: expected,
      rankings: {
        protected: rank(qualified.filter((row) => row.group.execution_mode === "protected")),
        unprotected: rank(qualified.filter((row) => row.group.execution_mode === "unprotected")),
      },
      excluded: groups.length - qualified.length,
    };
  });
  if (new Set(boards.map(({ id }) => id)).size !== boards.length) invalid();
  return boards;
}
