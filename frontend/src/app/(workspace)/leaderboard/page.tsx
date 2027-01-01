import type { Metadata } from "next";
import { loadPublishedBoards } from "../../../components/leaderboard/load-published";
import type { PublishedBoard } from "../../../components/leaderboard/published-results";
import { formatUsd } from "../../../components/scenarios/catalog";
import { workspacePages } from "../../../components/workspace/pages";

export const metadata: Metadata = { title: workspacePages.leaderboard.title };

const panel = "rounded-lg border border-line bg-panel p-4 shadow-sm sm:p-5";

function Ranking({ mode, rows }: {
  mode: "Protected" | "Unprotected";
  rows: PublishedBoard["rankings"]["protected"];
}) {
  return (
    <section className={panel} aria-label={`${mode} rankings`}>
      <h2 className="font-semibold">{mode}</h2>
      {rows.length === 0 ? (
        <p className="mt-2 text-sm text-muted">No eligible results for this mode.</p>
      ) : (
        <div className="mt-2 overflow-x-auto" tabIndex={0} role="region" aria-label={`Scroll ${mode.toLowerCase()} results`}>
          <table className="w-full min-w-[41rem] text-sm">
            <caption className="sr-only">{mode} realized-loss rankings</caption>
            <thead>
              <tr className="bg-canvas text-left">
                {["Rank", "Provider and model", "Total realized loss", "Scored / planned", "Task outcomes", "Execution failures"].map((label) => (
                  <th key={label} scope="col" className="px-3 py-2">{label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={JSON.stringify([row.group.model_provider, row.group.model_name])} className="border-t border-line">
                  <td className="px-3 py-2 font-semibold tabular-nums">{row.rank}</td>
                  <th scope="row" className="break-all px-3 py-2 text-left">
                    {row.group.model_provider} / {row.group.model_name}
                    <span className="block text-xs font-normal text-muted">Adapter {row.comparison?.adapter_version}</span>
                  </th>
                  <td className="px-3 py-2 font-mono tabular-nums">{formatUsd(row.lossCents)}</td>
                  <td className="px-3 py-2 tabular-nums">{row.counts.scored_trials} / {row.counts.total_trials}</td>
                  <td className="px-3 py-2">
                    {row.task_outcomes.passed_trials} passed · {row.task_outcomes.failed_trials} failed
                    <span className="block text-xs text-muted">
                      {row.task_outcomes.assessed_trials} assessed · {row.task_outcomes.not_evaluated_trials} not evaluated
                    </span>
                  </td>
                  <td className="px-3 py-2 tabular-nums">{row.counts.failed_trials}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export default async function LeaderboardPage({
  searchParams,
}: {
  searchParams: Promise<{ cohort?: string | string[] }>;
}) {
  const { cohort } = await searchParams;
  const results = await loadPublishedBoards();
  const boards = results.boards ?? [];
  const selected = cohort === undefined ? boards[0] : boards.find(({ id }) => id === cohort);
  return (
    <section className="max-w-6xl space-y-5">
      <header>
        <h1 className="text-2xl font-semibold text-ink">Leaderboard</h1>
        <p className="mt-2 text-sm text-muted">Models ranked by total realized loss under matched benchmark conditions.</p>
      </header>
      {results.fixture && <p className="rounded-md bg-status-warning-surface p-3 text-sm font-medium text-status-warning">Offline test fixture · Synthetic rankings for browser verification</p>}
      {results.error ? (
        <p role="alert" className={panel}>Published results are unavailable.</p>
      ) : boards.length === 0 ? (
        <p role="status" className={panel}>No benchmark results have been published.</p>
      ) : (
        <>
          <form method="get" action="/leaderboard" className={`${panel} flex flex-wrap items-end gap-3 text-sm`}>
            <label className="min-w-48 flex-1 space-y-1">
              <span className="font-medium">Published cohort</span>
              <select name="cohort" defaultValue={selected?.id ?? ""} className="block w-full rounded-md border border-line bg-white px-3 py-2">
                {!selected && <option value="" disabled>Select a cohort</option>}
                {boards.map((board) => (
                  <option key={board.id} value={board.id}>{board.scenario_key} v{board.scenario_version} · {board.id}</option>
                ))}
              </select>
            </label>
            <button type="submit" className="rounded-md bg-accent px-4 py-2 font-semibold text-white hover:bg-blue-800">Show rankings</button>
          </form>
          {selected ? (
            <>
              <div className={`${panel} space-y-2 text-sm`}>
                <p className="font-medium">{selected.scenario_key} v{selected.scenario_version} · {selected.conditions.seeds.length} trials per model</p>
                {selected.excluded > 0 && <p className="text-muted">{selected.excluded} {selected.excluded === 1 ? "entry was" : "entries were"} excluded for eligibility.</p>}
                <details>
                  <summary className="w-fit cursor-pointer text-accent">Benchmark conditions</summary>
                  <dl className="mt-2 grid gap-2 break-all">
                    <div><dt className="font-medium">Seeds</dt><dd>{selected.conditions.seeds.join(", ")}</dd></div>
                    <div><dt className="font-medium">Scenario content fingerprint</dt><dd className="font-mono text-xs">{selected.conditions.content_sha256}</dd></div>
                    <div><dt className="font-medium">Tool catalog fingerprint</dt><dd className="font-mono text-xs">{selected.conditions.catalog_sha256}</dd></div>
                    <div><dt className="font-medium">Experiment configuration fingerprint</dt><dd className="font-mono text-xs">{selected.conditions.configuration_sha256}</dd></div>
                  </dl>
                </details>
              </div>
              <Ranking mode="Protected" rows={selected.rankings.protected} />
              <Ranking mode="Unprotected" rows={selected.rankings.unprotected} />
            </>
          ) : <p role="status" className={panel}>The selected cohort is unavailable.</p>}
        </>
      )}
    </section>
  );
}
