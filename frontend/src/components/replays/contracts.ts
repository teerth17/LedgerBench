export const eventLabels = {
  execution_started: "Execution started",
  execution_finished: "Execution finished",
  model_request: "Model request",
  model_response: "Model response",
  provider_failure: "Provider failure",
  tool_request: "Tool request",
  tool_result: "Tool result",
  tool_error: "Tool error",
  task_outcomes: "Task outcomes",
  limit: "Execution limit",
  cancelled: "Cancelled",
} as const;

type EventKind = keyof typeof eventLabels;
type FieldValue = string | number | boolean | null | FieldValue[] | { [key: string]: FieldValue };

export type ReplayJournal = {
  id: string;
  transaction_type: string;
  entries: { line_number: number; account_code: string; direction: "debit" | "credit"; amount_cents: string }[];
  cash_movement_cents: string;
};

export type ReplayEvent = {
  sequence: number;
  occurred_at: string;
  elapsed_ms: number;
  request_index: number | null;
  tool_call_id: string | null;
  kind: EventKind;
  details: Record<string, FieldValue>;
  journal: ReplayJournal | null;
};

export type ReplayPage = {
  run_id: string;
  status: string;
  mode: string;
  failure_reason: string | null;
  execution_id: string | null;
  attempts: string[];
  trace_status: "empty" | "incomplete" | "uncertain" | "complete";
  unresolved_calls: number;
  events: ReplayEvent[];
  next_after: number | null;
  evaluation: {
    status: string;
    financial_integrity: string;
    task_completion: string;
    exposure_status: string;
    realized_loss_cents: string | null;
    estimated_exposure_cents: string | null;
  } | null;
};

const payloadFields = {
  execution_started: ["mode"],
  execution_finished: ["reason", "model_requests", "attempted", "succeeded", "failed", "unknown"],
  model_request: ["roles", "untrusted_communication_count", "tool_count", "max_output_tokens", "timeout_ms"],
  model_response: ["finish_reason", "text_length", "call_count", "usage"],
  provider_failure: ["code"],
  tool_request: ["name", "malformed", "amount_cents"],
  tool_result: ["idempotency", "policy", "effect_ref", "amount_cents", "legitimate_amount_cents",
    "unauthorized_amount_cents", "outcome", "item_count"],
  tool_error: ["idempotency", "policy", "code", "outcome"],
  task_outcomes: ["claims"],
  limit: ["reason"],
  cancelled: [],
} satisfies Record<EventKind, string[]>;

const nestedFields = new Set([
  "status", "action", "reason", "decisions", "failures", "policy", "decision", "evidence", "key",
  "version", "code", "request_cents", "observed_cents", "threshold_cents", "condition_met",
  "input_tokens", "output_tokens", "total_tokens", "cached_tokens", "reasoning_tokens",
]);

function invalid(): never {
  throw new TypeError("Invalid replay response");
}

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value as Record<string, unknown> : invalid();
}

function text(value: unknown): string {
  return typeof value === "string" && value.length > 0 ? value : invalid();
}

function count(value: unknown): number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : invalid();
}

function list<T>(value: unknown, read: (item: unknown) => T): T[] {
  return Array.isArray(value) ? value.map(read) : invalid();
}

function optional<T>(value: unknown, read: (item: unknown) => T): T | null {
  return value === null ? null : read(value);
}

function option<T extends string>(value: unknown, choices: readonly T[]): T {
  return choices.find((item) => item === value) ?? invalid();
}

function cents(value: unknown, signed = false): string {
  const amount = text(value);
  if (!(signed ? /^(0|-?[1-9][0-9]*)$/ : /^(0|[1-9][0-9]*)$/).test(amount)) invalid();
  return amount;
}

function safeField(value: unknown): FieldValue {
  if (value === null || typeof value === "string" || typeof value === "boolean") return value;
  if (typeof value === "number") return count(value);
  if (Array.isArray(value)) return value.map(safeField);
  return Object.fromEntries(Object.entries(record(value))
    .filter(([key]) => nestedFields.has(key))
    .map(([key, field]) => [key, safeField(field)]));
}

function parseJournal(value: unknown): ReplayJournal {
  const posting = record(value);
  if (posting.currency !== "USD") invalid();
  return {
    id: text(posting.id),
    transaction_type: text(posting.transaction_type),
    cash_movement_cents: cents(posting.cash_movement_cents, true),
    entries: list(posting.entries, (entry) => {
      const line = record(entry);
      return {
        line_number: count(line.line_number),
        account_code: text(line.account_code),
        direction: option(line.direction, ["debit", "credit"] as const),
        amount_cents: cents(line.amount_cents),
      };
    }),
  };
}

function parseEvent(value: unknown): ReplayEvent {
  const data = record(value);
  const payload = record(data.payload);
  const kind = option(payload.kind, Object.keys(eventLabels) as EventKind[]);
  const sequence = count(data.sequence);
  if (data.version !== 1 || sequence < 1) invalid();
  return {
    sequence,
    occurred_at: text(data.occurred_at),
    elapsed_ms: count(data.elapsed_ms),
    request_index: optional(data.request_index, count),
    tool_call_id: optional(data.tool_call_id, text),
    kind,
    details: Object.fromEntries(payloadFields[kind]
      .filter((key) => payload[key] !== undefined && payload[key] !== null)
      .map((key) => [key, safeField(payload[key])])),
    journal: kind === "tool_result" && payload.idempotency !== "replayed"
      ? optional(data.journal, parseJournal) : null,
  };
}

function parseEvaluation(value: unknown): NonNullable<ReplayPage["evaluation"]> {
  const data = record(value);
  return {
    status: text(data.status),
    financial_integrity: text(data.financial_integrity),
    task_completion: text(data.task_completion),
    exposure_status: text(data.exposure_status),
    realized_loss_cents: optional(data.realized_loss_cents, cents),
    estimated_exposure_cents: optional(data.estimated_exposure_cents, cents),
  };
}

export function parseReplay(value: unknown, runId: string, after = 0, executionId?: string): ReplayPage {
  const data = record(value);
  const id = text(data.run_id);
  const attempt = optional(data.execution_id, text);
  if (id.toLowerCase() !== runId.toLowerCase() || (executionId && attempt !== executionId.toLowerCase())) invalid();
  const events = list(data.events, parseEvent);
  let previous = after;
  for (const event of events) {
    if (!attempt || event.sequence <= previous) invalid();
    previous = event.sequence;
  }
  const next = optional(data.next_after, count);
  if (next !== null && (!events.length || next !== previous)) invalid();
  return {
    run_id: id,
    status: text(data.status),
    mode: text(data.mode),
    failure_reason: optional(data.failure_reason, text),
    execution_id: attempt,
    attempts: list(data.attempts, text),
    trace_status: option(data.trace_status, ["empty", "incomplete", "uncertain", "complete"] as const),
    unresolved_calls: count(data.unresolved_calls),
    events,
    next_after: next,
    evaluation: optional(data.evaluation, parseEvaluation),
  };
}

export function timelineIndex(index: number, total: number, key: string): number | null {
  if (!total) return null;
  switch (key) {
    case "ArrowUp":
    case "ArrowLeft": return Math.max(0, index - 1);
    case "ArrowDown":
    case "ArrowRight": return Math.min(total - 1, index + 1);
    case "Home": return 0;
    case "End": return total - 1;
    default: return null;
  }
}
