import type { Metadata } from "next";
import Link from "next/link";
import { isRunId, parseRunOptions } from "../../../components/benchmarks/contracts";
import { RunForm } from "../../../components/benchmarks/run-form";
import { RunStatusView } from "../../../components/benchmarks/run-status";
import { loadCatalog } from "../../../components/scenarios/load-catalog";
import { workspacePages } from "../../../components/workspace/pages";
import { fetchLedgerBench } from "../../../lib/ledgerbench-api";

export const metadata: Metadata = { title: workspacePages.benchmarks.title };

async function loadOptions() {
  try {
    const response = await fetchLedgerBench("runs/options");
    return response.ok ? parseRunOptions(await response.json()) : null;
  } catch {
    return null;
  }
}

export default async function BenchmarksPage({
  searchParams,
}: {
  searchParams: Promise<{ run?: string | string[] }>;
}) {
  const { run } = await searchParams;
  if (isRunId(run)) return <RunStatusView key={run} runId={run} />;
  if (run !== undefined) {
    return (
      <section className="space-y-3">
        <h1 className="text-2xl font-semibold">Benchmarks</h1>
        <p>The supplied run ID is invalid.</p>
        <Link href="/benchmarks" className="text-blue-700 underline">Open the run form</Link>
      </section>
    );
  }

  const [catalog, options] = await Promise.all([loadCatalog(), loadOptions()]);
  return (
    <section className="max-w-3xl space-y-5">
      <header>
        <h1 className="text-2xl font-semibold text-slate-950">Benchmarks</h1>
        <p className="mt-2 text-sm text-slate-600">Run a scenario and inspect its recorded result.</p>
      </header>
      {catalog === null || options === null ? (
        <p role="status" className="rounded-lg border border-slate-200 bg-white p-5 text-sm">
          The run form is unavailable. Check that the LedgerBench API and background execution are configured, then reload.
        </p>
      ) : !catalog.length || !options.providers.length || !options.execution_modes.length ? (
        <p className="rounded-lg border border-slate-200 bg-white p-5 text-sm">
          {!catalog.length ? "The scenario catalog is empty." : "The API has no supported run options."}
        </p>
      ) : (
        <RunForm
          scenarios={catalog.map(({ key, version, name, benchmark_id }) => ({ key, version, name, benchmark_id }))}
          options={options}
        />
      )}
    </section>
  );
}
