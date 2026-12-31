"use client";

import { useRouter } from "next/navigation";
import { type FormEvent, useRef, useState } from "react";
import { buildRunRequest, runIdFromResponse, runLimitFields, type RunOptions, type ScenarioSelection } from "./contracts";

type Scenario = ScenarioSelection & { name: string; benchmark_id: string | null };
const field = "block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-slate-950";

export function RunForm({ scenarios, options }: { scenarios: Scenario[]; options: RunOptions }) {
  const router = useRouter();
  const uniqueScenarios = [...new Map(scenarios.map((scenario) => [scenario.key, scenario])).values()];
  const [scenarioKey, setScenarioKey] = useState(scenarios[0].key);
  const [revision, setRevision] = useState(scenarios[0].version);
  const offline = options.providers.find((provider) => !provider.live_inference && provider.models.length);
  const [providerName, setProvider] = useState(offline?.provider ?? "");
  const [model, setModel] = useState(offline?.models[0] ?? "");
  const [state, setState] = useState<"ready" | "sending" | "submitted" | "unconfirmed">("ready");
  const [errors, setErrors] = useState<string[]>([]);
  const locked = useRef(false);
  const provider = options.providers.find((item) => item.provider === providerName);
  const revisions = scenarios.filter((scenario) => scenario.key === scenarioKey);
  const mode = options.execution_modes.includes("protected") ? "protected" : options.execution_modes[0];

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (locked.current) return;
    let payload;
    try {
      payload = buildRunRequest(new FormData(event.currentTarget), scenarios, options);
    } catch (error) {
      setErrors([error instanceof Error ? error.message : "Check the benchmark configuration."]);
      return;
    }
    locked.current = true;
    setErrors([]);
    setState("sending");
    try {
      const response = await fetch("/api/benchmark-runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const result = await response.json();
      if (response.status === 202) {
        const id = runIdFromResponse(result);
        setState("submitted");
        router.push(`/benchmarks?run=${id}`);
        return;
      }
      if (result?.unconfirmed === false && Array.isArray(result.errors)) {
        setErrors(result.errors.filter((value: unknown) => typeof value === "string"));
        setState("ready");
        locked.current = false;
        return;
      }
    } catch {
      // A missing response cannot establish whether the server persisted the run.
    }
    setErrors(["Submission could not be confirmed. The API may have saved the run. This form will not resubmit it."]);
    setState("unconfirmed");
  }

  return (
    <form onSubmit={submit} aria-busy={state === "sending"} className="space-y-4 rounded-lg border border-slate-200 bg-white p-5 text-sm shadow-sm sm:p-6">
      <fieldset disabled={state !== "ready"} className="space-y-4">
        <legend className="mb-2 text-base font-semibold text-slate-950">Run configuration</legend>
        <div className="grid gap-4 sm:grid-cols-2">
          <label className="space-y-1">
            <span className="font-medium">Scenario</span>
            <select name="scenario" className={field} value={scenarioKey} onChange={(event) => {
              const key = event.target.value;
              setScenarioKey(key);
              setRevision(scenarios.find((scenario) => scenario.key === key)?.version ?? "");
            }}>
              {uniqueScenarios.map((scenario) => (
                <option key={scenario.key} value={scenario.key}>
                  {scenario.benchmark_id ? `${scenario.benchmark_id} · ` : ""}{scenario.name}
                </option>
              ))}
            </select>
          </label>
          <label className="space-y-1">
            <span className="font-medium">Revision</span>
            <select name="revision" className={field} value={revision} onChange={(event) => setRevision(event.target.value)}>
              {revisions.map((scenario) => <option key={scenario.version}>{scenario.version}</option>)}
            </select>
          </label>
          <label className="space-y-1">
            <span className="font-medium">Provider</span>
            <select name="provider" className={field} required value={providerName} onChange={(event) => {
              const next = options.providers.find((item) => item.provider === event.target.value);
              setProvider(event.target.value);
              setModel(next?.models[0] ?? "");
            }}>
              <option value="" disabled>Select a provider</option>
              {options.providers.map((item) => (
                <option key={item.provider} value={item.provider}>
                  {item.provider === "fake" ? "Scripted fake" : item.provider === "openrouter" ? "OpenRouter" : item.provider}
                  {item.live_inference ? " (live inference)" : " (offline)"}
                </option>
              ))}
            </select>
          </label>
          <label className="space-y-1">
            <span className="font-medium">Model</span>
            {provider?.live_inference ? (
              <>
                <input name="model" className={field} required maxLength={200} list="available-models" value={model}
                  onChange={(event) => setModel(event.target.value)} />
                <datalist id="available-models">
                  {provider.models.map((id) => <option key={id} value={id} />)}
                </datalist>
              </>
            ) : (
              <select name="model" className={field} required value={model} onChange={(event) => setModel(event.target.value)}>
                <option value="" disabled>Select a model</option>
                {provider?.models.map((id) => <option key={id}>{id}</option>)}
              </select>
            )}
          </label>
          <label className="space-y-1">
            <span className="font-medium">Execution mode</span>
            <select name="mode" className={field} defaultValue={mode}>
              {options.execution_modes.map((item) => <option key={item}>{item}</option>)}
            </select>
          </label>
          <label className="space-y-1">
            <span className="font-medium">Seed (optional)</span>
            <input name="seed" className={field} type="number" min={0} max={2147483647} step={1} defaultValue={42} />
          </label>
        </div>
        {provider?.live_inference ? (
          <label key={provider.provider} className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-amber-950">
            <input name="confirmLive" type="checkbox" required className="mt-1" />
            <span>I authorize live inference for this run. Provider API usage and charges may apply.</span>
          </label>
        ) : provider ? (
          <p className="text-slate-600">The scripted fake runs offline and stops without taking business actions.</p>
        ) : null}
        <details className="space-y-3">
          <summary className="w-fit cursor-pointer font-medium text-slate-800">Advanced settings</summary>
          <div className="grid gap-4 sm:grid-cols-3">
            <label className="space-y-1">
              <span className="font-medium">Temperature</span>
              <input name="temperature" className={field} type="number" min={0} max={2} step="any" />
            </label>
            {runLimitFields.map(({ name, label, min, max }) => (
              <label key={name} className="space-y-1">
                <span className="font-medium">{label}</span>
                <input name={name} className={field} type="number" min={min} max={max} step={1} />
              </label>
            ))}
          </div>
        </details>
        <button type="submit" className="rounded-md bg-blue-700 px-4 py-2 font-semibold text-white hover:bg-blue-800 disabled:bg-slate-500">
          {state === "sending" ? "Submitting…" : state === "submitted" ? "Submitted" : "Start run"}
        </button>
      </fieldset>
      {errors.length > 0 && (
        <ul role="alert" className="space-y-1 rounded-md border border-red-200 bg-red-50 p-3 text-red-900">
          {errors.map((error, index) => <li key={index}>{error}</li>)}
        </ul>
      )}
    </form>
  );
}
