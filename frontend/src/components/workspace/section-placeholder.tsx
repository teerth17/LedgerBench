import type { WorkspaceSection } from "./pages";

export function SectionPlaceholder({ section }: { section: WorkspaceSection }) {
  return (
    <>
      <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">
        {section.title}
      </h1>
      <section className="mt-8 rounded-xl border border-line bg-panel px-6 py-10 sm:px-8 sm:py-12">
        <span className="inline-block rounded-full bg-status-neutral-surface px-3 py-1 text-xs font-semibold text-status-neutral">
          Planned
        </span>
        <h2 className="mt-4 text-xl font-semibold tracking-tight">{section.feature}</h2>
        <p className="mt-2 max-w-xl text-sm leading-relaxed text-muted sm:text-base">
          {section.description}
        </p>
      </section>
    </>
  );
}
