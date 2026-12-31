import type { Metadata } from "next";
import Link from "next/link";
import { workspacePages, workspaceSections } from "../../../components/workspace/pages";

export const metadata: Metadata = { title: workspacePages.overview.title };

export default function OverviewPage() {
  return (
    <>
      <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">Overview</h1>
      <p className="mt-3 max-w-2xl text-base leading-relaxed text-muted">
        Reproducible financial-risk benchmarks for AI agents in simulated businesses.
      </p>
      <section aria-labelledby="workspace-sections" className="mt-10">
        <h2 id="workspace-sections" className="text-lg font-semibold tracking-tight">
          Explore the workspace
        </h2>
        <ul className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
          {workspaceSections.map(({ href, title, description }) => (
            <li key={href}>
              <Link
                href={href}
                className="group block h-full rounded-xl border border-line bg-panel p-5 hover:border-accent"
              >
                <div className="flex items-center justify-between gap-3">
                  <h3 className="font-semibold group-hover:text-accent">{title}</h3>
                  <span aria-hidden="true" className="text-accent">→</span>
                </div>
                <p className="mt-2 text-sm leading-relaxed text-muted">{description}</p>
              </Link>
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}
