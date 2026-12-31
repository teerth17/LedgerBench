import type { Metadata } from "next";
import { isRunId } from "../../../components/benchmarks/contracts";
import { ComparisonDashboard } from "../../../components/comparisons/dashboard";
import { loadSuiteComparison } from "../../../components/comparisons/load-suite";
import { workspacePages } from "../../../components/workspace/pages";

export const metadata: Metadata = { title: workspacePages.comparisons.title };

const input = "block w-full rounded-md border border-line px-3 py-2 font-mono";

export default async function ComparisonsPage({
  searchParams,
}: {
  searchParams: Promise<{ left?: string | string[]; right?: string | string[] }>;
}) {
  const { left, right } = await searchParams;
  const requested = left !== undefined || right !== undefined;
  const leftId = isRunId(left) ? left.toLowerCase() : null;
  const rightId = right === undefined || right === "" ? leftId : isRunId(right) ? right.toLowerCase() : null;
  const sameSuite = leftId === rightId;
  const [first, second] = leftId && rightId ? await Promise.all([
    loadSuiteComparison(leftId),
    sameSuite ? null : loadSuiteComparison(rightId),
  ]) : [null, null];
  const leftSuite = first?.suite;
  const rightSuite = sameSuite ? leftSuite : second?.suite;

  return (
    <section className="max-w-6xl space-y-5">
      <header>
        <h1 className="text-2xl font-semibold text-ink">Comparisons</h1>
        <p className="mt-2 text-sm text-muted">Compare recorded financial outcomes across models or execution modes.</p>
      </header>
      <form method="get" action="/comparisons" className="grid items-end gap-4 rounded-lg border border-line bg-panel p-4 text-sm sm:grid-cols-[1fr_1fr_auto]">
        <label className="min-w-0 space-y-1">
          <span className="font-medium">Suite ID</span>
          <input name="left" type="text" autoCapitalize="none" spellCheck={false} required maxLength={36}
            defaultValue={typeof left === "string" ? left : ""} className={input} />
        </label>
        <label className="min-w-0 space-y-1">
          <span className="font-medium">Second suite ID (optional)</span>
          <input name="right" type="text" autoCapitalize="none" spellCheck={false} maxLength={36}
            defaultValue={typeof right === "string" ? right : ""} className={input} />
        </label>
        <button type="submit" className="rounded-md bg-accent px-4 py-2 font-semibold text-white hover:bg-blue-800">
          Load results
        </button>
      </form>
      {!requested && <p className="text-sm text-muted">Enter one suite ID to compare groups within that suite.</p>}
      {requested && (!leftId || !rightId) && <p role="alert" className="text-sm text-status-error">Enter a valid UUID for each suite.</p>}
      {first?.error && <p role="alert" className="text-sm text-status-error">Left suite · {first.error}</p>}
      {second?.error && <p role="alert" className="text-sm text-status-error">Right suite · {second.error}</p>}
      {leftSuite && rightSuite && <ComparisonDashboard key={`${leftSuite.id}/${rightSuite.id}`} leftSuite={leftSuite} rightSuite={rightSuite} />}
    </section>
  );
}
