import type { Metadata } from "next";
import { isRunId } from "../../../components/benchmarks/contracts";
import { ReplayViewer } from "../../../components/replays/replay-viewer";
import { workspacePages } from "../../../components/workspace/pages";

export const metadata: Metadata = { title: workspacePages.replays.title };

export default async function ReplaysPage({
  searchParams,
}: {
  searchParams: Promise<{ run?: string | string[]; attempt?: string | string[] }>;
}) {
  const { run, attempt } = await searchParams;
  const valid = isRunId(run) && (attempt === undefined || isRunId(attempt));
  return (
    <section className="max-w-6xl space-y-5">
      <header>
        <h1 className="text-2xl font-semibold text-slate-950">Replays</h1>
        <p className="mt-2 text-sm text-slate-600">Inspect a run’s recorded events and linked financial postings.</p>
      </header>
      <form action="/replays" method="get" className="flex flex-wrap items-end gap-3 rounded-lg border border-slate-200 bg-white p-4">
        <label className="min-w-56 flex-1 space-y-1 text-sm">
          <span className="font-medium">Benchmark run ID</span>
          <input name="run" type="text" required maxLength={36} autoCapitalize="none" spellCheck={false}
            defaultValue={typeof run === "string" ? run : ""}
            className="block w-full rounded-md border border-slate-300 px-3 py-2 font-mono" />
        </label>
        <button type="submit" className="rounded-md bg-blue-700 px-4 py-2 text-sm font-semibold text-white hover:bg-blue-800">
          Open replay
        </button>
      </form>
      {valid
        ? <ReplayViewer key={`${run}/${attempt ?? ""}`} runId={run} attempt={attempt} />
        : (run !== undefined || attempt !== undefined) &&
          <p role="alert" className="text-sm text-red-800">Enter a valid run UUID to open a replay.</p>}
    </section>
  );
}
