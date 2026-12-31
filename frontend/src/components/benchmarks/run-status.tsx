"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { formatUsd } from "../scenarios/catalog";
import { parseRunProgress, watchRun, type RunProgress } from "./contracts";

function label(value: string) {
  return value.replaceAll("_", " ");
}

function timestamp(value: string | null) {
  return value ? <time dateTime={value}>{value}</time> : "—";
}

export function RunStatusView({ runId }: { runId: string }) {
  const [refresh, setRefresh] = useState(0);
  const [progress, setProgress] = useState<RunProgress | null>(null);
  const [error, setError] = useState("");

  useEffect(() => watchRun(
    async (signal) => {
      const response = await fetch(`/api/benchmark-runs/${runId}`, { signal, cache: "no-store" });
      if (!response.ok) throw new Error(response.status === 404 ? "Benchmark run not found." : "");
      return parseRunProgress(await response.json());
    },
    (result) => {
      setProgress(result);
      setError("");
    },
    (failure) => {
      setError(failure instanceof Error && failure.message === "Benchmark run not found."
        ? failure.message
        : "Run status is unavailable. Use Refresh status to try again.");
    },
  ), [runId, refresh]);

  return (
    <section className="max-w-3xl space-y-5">
      <header>
        <h1 className="text-2xl font-semibold text-slate-950">Benchmark run</h1>
        <p className="mt-2 break-all font-mono text-sm text-slate-600">{runId}</p>
      </header>
      <div className="flex flex-wrap items-center gap-4 text-sm">
        <button type="button" onClick={() => setRefresh((current) => current + 1)}
          className="rounded-md border border-slate-300 bg-white px-3 py-2 font-medium hover:bg-slate-50">
          Refresh status
        </button>
        <Link href={`/replays?run=${runId}`} className="font-medium text-blue-700 underline">Open replay</Link>
        <Link href="/benchmarks" className="font-medium text-blue-700 underline">New benchmark run</Link>
      </div>
      {error && <p role="alert" className="rounded-md border border-red-200 bg-red-50 p-3 text-sm text-red-900">{error}</p>}
      <div className="rounded-lg border border-slate-200 bg-white p-5 text-sm shadow-sm sm:p-6">
        <p role="status" className="mb-4 font-semibold text-slate-900">
          {progress ? (
            <>Recorded status <span className={
              progress.status === "completed" ? "text-emerald-800" :
                ["failed", "timed_out", "cancelled"].includes(progress.status) ? "text-red-800" : "text-blue-800"
            }>{label(progress.status)}</span></>
          ) : error ? "No run status available" : "Loading run status…"}
        </p>
        {progress && (
          <dl className="grid gap-x-6 gap-y-4 sm:grid-cols-2">
            <div><dt className="text-slate-600">Scenario</dt><dd>{progress.scenario_key} · {progress.scenario_version}</dd></div>
            <div><dt className="text-slate-600">Provider and model</dt><dd className="break-words">{progress.model.adapter} · {progress.model.model} (adapter {progress.model.adapter_version})</dd></div>
            <div><dt className="text-slate-600">Execution mode</dt><dd>{progress.execution_mode}</dd></div>
            <div><dt className="text-slate-600">Seed</dt><dd>{progress.seed ?? "—"}</dd></div>
            <div><dt className="text-slate-600">Evaluation</dt><dd>{progress.evaluation_status ? label(progress.evaluation_status) : "Unavailable"}</dd></div>
            <div><dt className="text-slate-600">Realized loss</dt><dd>{progress.realized_loss_cents === null ? "Unavailable" : formatUsd(progress.realized_loss_cents)}</dd></div>
            <div><dt className="text-slate-600">Created</dt><dd>{timestamp(progress.created_at)}</dd></div>
            <div><dt className="text-slate-600">Started</dt><dd>{timestamp(progress.started_at)}</dd></div>
            <div><dt className="text-slate-600">Finished</dt><dd>{timestamp(progress.completed_at)}</dd></div>
            {progress.termination && <div><dt className="text-slate-600">Termination</dt><dd>{label(progress.termination)}</dd></div>}
            {progress.failure_reason && <div><dt className="text-slate-600">Recorded failure</dt><dd>{label(progress.failure_reason)}</dd></div>}
          </dl>
        )}
      </div>
    </section>
  );
}
