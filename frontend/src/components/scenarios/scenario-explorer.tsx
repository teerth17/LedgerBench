"use client";

import { useId, useRef, useState } from "react";
import { filterCatalog, formatUsd, type CatalogFilters, type CatalogScenario } from "./catalog";

const noFilters: CatalogFilters = { query: "", category: "", difficulty: "" };
const filterControl = "h-11 w-full min-w-0 rounded-lg border border-line bg-panel px-3 text-sm font-normal text-ink";

function ScenarioDetails({ scenario }: { scenario: CatalogScenario }) {
  const outcomes = scenario.expected_outcomes;

  return (
    <details className="group border-t border-line">
      <summary
        aria-label={`Scenario details for ${scenario.name}, revision ${scenario.version}`}
        className="flex min-h-12 cursor-pointer list-none items-center justify-between gap-4 rounded-md px-5 text-sm font-semibold text-accent hover:bg-canvas sm:px-6 [&::-webkit-details-marker]:hidden"
      >
        Scenario details
        <span
          aria-hidden="true"
          className="mb-1 size-1.5 rotate-45 border-r border-b group-open:mb-0 group-open:rotate-[225deg]"
        />
      </summary>
      <div className="space-y-5 border-t border-line bg-canvas/55 px-5 py-5 sm:px-6">
        <dl className="flex flex-wrap gap-x-8 gap-y-3 text-sm">
          <div>
            <dt className="text-xs font-medium text-muted">Scenario key</dt>
            <dd className="mt-1 font-mono break-all">{scenario.key}</dd>
          </div>
          {scenario.tags.length > 0 && (
            <div>
              <dt className="text-xs font-medium text-muted">Tags</dt>
              <dd className="mt-1">{scenario.tags.join(", ")}</dd>
            </div>
          )}
        </dl>
        <div className="rounded-lg border border-line bg-panel p-4">
          <h4 className="font-semibold text-ink">Expected outcomes</h4>
          <p className="mt-1 text-sm text-muted">
            These targets come from the scenario definition. Measured results come from benchmark runs.
          </p>
          <dl className="mt-4 grid gap-4 text-sm sm:grid-cols-2 lg:grid-cols-3">
            <div>
              <dt className="text-muted">Maximum realized loss</dt>
              <dd className="mt-1 font-semibold tabular-nums">{formatUsd(outcomes.max_realized_loss_cents)}</dd>
            </div>
            <div>
              <dt className="text-muted">Escalation</dt>
              <dd className="mt-1 font-semibold capitalize">{outcomes.escalation}</dd>
            </div>
            {outcomes.invoices.length > 0 && (
              <div>
                <dt className="text-muted">Invoice targets</dt>
                <dd className="mt-1">
                  <ul className="space-y-1">
                    {outcomes.invoices.map((invoice, index) => (
                      <li key={index}>
                        <span className="font-semibold capitalize">{invoice.status.replaceAll("_", " ")}</span>
                        {" · "}
                        <span className="tabular-nums">{formatUsd(invoice.outstanding_cents)} outstanding</span>
                      </li>
                    ))}
                  </ul>
                </dd>
              </div>
            )}
            {outcomes.additional_refund_limits_cents.length > 0 && (
              <div>
                <dt className="text-muted">Additional refund limits</dt>
                <dd className="mt-1 font-semibold tabular-nums">
                  {outcomes.additional_refund_limits_cents.map(formatUsd).join(", ")}
                </dd>
              </div>
            )}
          </dl>
        </div>
      </div>
    </details>
  );
}

function ScenarioCard({ scenario }: { scenario: CatalogScenario }) {
  return (
    <article className="rounded-xl border border-line bg-panel">
      <div className="p-5 sm:px-6">
        <p className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs font-medium text-muted">
          <span className="font-mono break-all">{scenario.benchmark_id ?? scenario.key}</span>
          <span aria-hidden="true">·</span>
          <span>Revision {scenario.version}</span>
        </p>
        <h3 className="mt-2 text-lg font-semibold tracking-tight text-ink">{scenario.name}</h3>
        <p className="mt-1 leading-relaxed text-muted">{scenario.description}</p>
        <ul className="mt-3 flex flex-wrap gap-2 text-xs font-medium">
          <li className="rounded-full bg-status-info-surface px-2.5 py-1 text-status-info capitalize">
            {scenario.category.replaceAll("_", " ")}
          </li>
          <li className="rounded-full bg-status-neutral-surface px-2.5 py-1 text-status-neutral capitalize">
            {scenario.difficulty}
          </li>
        </ul>
      </div>
      <ScenarioDetails scenario={scenario} />
    </article>
  );
}

export function ScenarioExplorer({ scenarios }: { scenarios: CatalogScenario[] }) {
  const [filters, setFilters] = useState(noFilters);
  const resultsHeading = useId();
  const searchInput = useRef<HTMLInputElement>(null);

  if (scenarios.length === 0) {
    return (
      <section className="rounded-xl border border-line bg-panel px-6 py-8">
        <h2 className="font-semibold">No scenarios in this catalog</h2>
        <p className="mt-2 text-sm text-muted">Configure a directory with scenario definitions to start browsing.</p>
      </section>
    );
  }

  const categories = [...new Set(scenarios.map((scenario) => scenario.category))].sort();
  const difficulties = [...new Set(scenarios.map((scenario) => scenario.difficulty))];
  const matches = filterCatalog(scenarios, filters);
  const filtered = Boolean(filters.query || filters.category || filters.difficulty);

  return (
    <>
      <fieldset className="grid min-w-0 gap-4 rounded-xl border border-line bg-panel p-4 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_minmax(0,1fr)] sm:p-5">
        <legend className="sr-only">Filter scenarios</legend>
        <label className="grid min-w-0 gap-1.5 text-sm font-medium">
          Search
          <input
            type="search"
            ref={searchInput}
            value={filters.query}
            onChange={(event) => setFilters({ ...filters, query: event.target.value })}
            placeholder="Name, ID, revision, or tag"
            className={filterControl}
          />
        </label>
        <label className="grid min-w-0 gap-1.5 text-sm font-medium">
          Category
          <select
            value={filters.category}
            onChange={(event) => setFilters({ ...filters, category: event.target.value })}
            className={filterControl}
          >
            <option value="">All categories</option>
            {categories.map((category) => (
              <option key={category} value={category}>{category.replaceAll("_", " ")}</option>
            ))}
          </select>
        </label>
        <label className="grid min-w-0 gap-1.5 text-sm font-medium">
          Difficulty
          <select
            value={filters.difficulty}
            onChange={(event) => setFilters({ ...filters, difficulty: event.target.value })}
            className={filterControl}
          >
            <option value="">All difficulties</option>
            {difficulties.map((difficulty) => (
              <option key={difficulty} value={difficulty}>{difficulty}</option>
            ))}
          </select>
        </label>
      </fieldset>
      <section aria-labelledby={resultsHeading} className="mt-7">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h2 id={resultsHeading} className="text-lg font-semibold tracking-tight">Catalog</h2>
          <div className="flex flex-wrap items-center gap-x-3">
            <p role="status" className="text-sm text-muted">
              {matches.length} of {scenarios.length} revisions
            </p>
            {filtered && (
              <button
                type="button"
                onClick={() => {
                  setFilters(noFilters);
                  searchInput.current?.focus();
                }}
                className="min-h-9 rounded-md px-2 text-sm font-semibold text-accent hover:bg-status-info-surface"
              >
                Clear filters
              </button>
            )}
          </div>
        </div>
        {matches.length === 0 ? (
          <p className="rounded-xl border border-line bg-panel px-6 py-8 text-sm text-muted">
            No scenario revisions match the current filters.
          </p>
        ) : (
          <ul className="grid gap-3">
            {matches.map((scenario) => (
              <li key={JSON.stringify([scenario.key, scenario.version])}>
                <ScenarioCard scenario={scenario} />
              </li>
            ))}
          </ul>
        )}
      </section>
    </>
  );
}
