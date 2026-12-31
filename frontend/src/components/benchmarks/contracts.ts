const modes = ["protected", "unprotected"] as const;
const states = [
  "queued", "initializing", "running", "evaluating", "completed", "failed", "cancelled", "timed_out",
] as const;
const evaluations = ["passed", "failed", "not_evaluated"] as const;

export type ExecutionMode = (typeof modes)[number];
export type RunState = (typeof states)[number];
export type ProviderOption = { provider: string; models: string[]; live_inference: boolean };
export type RunOptions = { providers: ProviderOption[]; execution_modes: ExecutionMode[] };
export type ScenarioSelection = { key: string; version: string };
export type RunProgress = {
  run_id: string;
  status: RunState;
  model: { adapter: string; model: string; adapter_version: string };
  scenario_key: string;
  scenario_version: string;
  execution_mode: ExecutionMode;
  seed: number | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  failure_reason: string | null;
  termination: string | null;
  evaluation_status: (typeof evaluations)[number] | null;
  realized_loss_cents: string | null;
};

function invalid(): never {
  throw new TypeError("Invalid benchmark response");
}

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : invalid();
}

function text(value: unknown): string {
  return typeof value === "string" && value ? value : invalid();
}

function nullableText(value: unknown) {
  return value === null ? null : text(value);
}

function option<T extends string>(value: unknown, choices: readonly T[]): T {
  return choices.find((choice) => choice === value) ?? invalid();
}

function array<T>(value: unknown, parse: (item: unknown) => T): T[] {
  return Array.isArray(value) ? value.map(parse) : invalid();
}

export function isRunId(value: unknown): value is string {
  return typeof value === "string" && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value);
}

export function runIdFromResponse(value: unknown): string {
  const id = record(value).run_id;
  return isRunId(id) ? id : invalid();
}

export function parseRunOptions(value: unknown): RunOptions {
  const options = record(value);
  return {
    providers: array(options.providers, (value) => {
      const provider = record(value);
      if (typeof provider.live_inference !== "boolean") invalid();
      return {
        provider: text(provider.provider),
        models: array(provider.models, text),
        live_inference: provider.live_inference,
      };
    }),
    execution_modes: array(options.execution_modes, (mode) => option(mode, modes)),
  };
}

export function parseRunProgress(value: unknown): RunProgress {
  const data = record(value);
  const model = record(data.model);
  const loss = nullableText(data.realized_loss_cents);
  const seed = data.seed;
  if (loss !== null && !/^(0|[1-9][0-9]*)$/.test(loss)) invalid();
  if (seed !== null && (typeof seed !== "number" || !Number.isSafeInteger(seed))) invalid();
  return {
    run_id: runIdFromResponse(data),
    status: option(data.status, states),
    model: { adapter: text(model.adapter), model: text(model.model), adapter_version: text(model.adapter_version) },
    scenario_key: text(data.scenario_key),
    scenario_version: text(data.scenario_version),
    execution_mode: option(data.execution_mode, modes),
    seed,
    created_at: text(data.created_at),
    started_at: nullableText(data.started_at),
    completed_at: nullableText(data.completed_at),
    failure_reason: nullableText(data.failure_reason),
    termination: nullableText(data.termination),
    evaluation_status: data.evaluation_status === null ? null : option(data.evaluation_status, evaluations),
    realized_loss_cents: loss,
  };
}

export function isTerminal(status: RunState): boolean {
  return status === "completed" || status === "failed" || status === "cancelled" || status === "timed_out";
}

export function watchRun(
  read: (signal: AbortSignal) => Promise<RunProgress>,
  onProgress: (progress: RunProgress) => void,
  onError: (error: unknown) => void,
) {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;

  async function poll() {
    try {
      const progress = await read(controller.signal);
      if (controller.signal.aborted) return;
      onProgress(progress);
      if (!isTerminal(progress.status) && !controller.signal.aborted) {
        timer = setTimeout(() => void poll(), 2_000);
      }
    } catch (error) {
      if (!controller.signal.aborted) onError(error);
    }
  }

  void poll();
  return () => {
    controller.abort();
    clearTimeout(timer);
  };
}

function optionalNumber(form: FormData, field: string, label: string, min: number, max: number, whole = true) {
  const value = String(form.get(field) ?? "").trim();
  if (!value) return null;
  const number = Number(value);
  if (!Number.isFinite(number) || number < min || number > max || (whole && !Number.isInteger(number))) {
    throw new Error(`${label} must be ${whole ? "a whole number" : "a number"} from ${min} to ${max}.`);
  }
  return number;
}

export const runLimitFields = [
  { name: "max_output_tokens", label: "Maximum output tokens", min: 1, max: 131_072 },
  { name: "max_model_requests", label: "Maximum model requests", min: 1, max: 512 },
  { name: "max_tool_calls", label: "Maximum tool calls", min: 0, max: 1_000 },
  { name: "timeout_seconds", label: "Run timeout (seconds)", min: 1, max: 3_600 },
  { name: "request_timeout_seconds", label: "Request timeout (seconds)", min: 1, max: 600 },
] as const;

export function buildRunRequest(form: FormData, scenarios: ScenarioSelection[], options: RunOptions) {
  const key = form.get("scenario");
  const version = form.get("revision");
  const scenario = scenarios.find((item) => item.key === key && item.version === version);
  if (!scenario) throw new Error("Select a scenario and revision from the catalog.");
  const provider = options.providers.find((item) => item.provider === form.get("provider"));
  if (!provider) throw new Error("Select a supported provider.");
  const model = String(form.get("model") ?? "").trim();
  if (!model || model.length > 200 || model.includes("\0") || (!provider.live_inference && !provider.models.includes(model))) {
    throw new Error("Select a supported model or enter its exact model ID.");
  }
  const mode = options.execution_modes.find((item) => item === form.get("mode"));
  if (!mode) throw new Error("Select a supported execution mode.");
  if (provider.live_inference && form.get("confirmLive") !== "on") {
    throw new Error("Confirm that this run can use live inference.");
  }
  const seed = optionalNumber(form, "seed", "Seed", 0, 2_147_483_647);
  const temperature = optionalNumber(form, "temperature", "Temperature", 0, 2, false);
  const limits = Object.fromEntries(runLimitFields.flatMap(({ name, label, min, max }) => {
    const value = optionalNumber(form, name, label, min, max);
    return value === null ? [] : [[name, value]];
  }));
  return {
    run: {
      scenario_key: scenario.key,
      scenario_version: scenario.version,
      model_provider: provider.provider,
      model_name: model,
      execution_mode: mode,
    },
    generation: { seed, temperature },
    limits,
  };
}

const publicErrors = new Set([
  "Background execution is not configured.",
  "Unknown scenario or mismatched model.",
  "The background run queue is full.",
  "Unsupported model provider.",
  "Invalid model or unsupported model settings.",
  "Model provider credentials are missing or invalid.",
  "The model adapter is unavailable.",
  "Benchmark run not found.",
]);

export function backendErrors(payload: unknown): string[] {
  if (payload === null || typeof payload !== "object" || !("detail" in payload)) return [];
  const { detail } = payload;
  if (typeof detail === "string" && publicErrors.has(detail)) return [detail];
  if (!Array.isArray(detail)) return [];
  return detail.flatMap((entry: unknown) => {
    if (entry === null || typeof entry !== "object" || !("loc" in entry) || !("msg" in entry)) return [];
    if (!Array.isArray(entry.loc) || typeof entry.msg !== "string") return [];
    const path = entry.loc.slice(1).filter((key: unknown) => typeof key === "string" && /^[a-z_]+$/.test(key));
    return [path.length ? `${path.join(".")}: ${entry.msg}` : entry.msg];
  });
}
