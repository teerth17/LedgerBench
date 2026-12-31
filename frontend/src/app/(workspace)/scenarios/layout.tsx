import type { Metadata } from "next";
import type { ReactNode } from "react";
import { workspacePages } from "../../../components/workspace/pages";

export const metadata: Metadata = { title: workspacePages.scenarios.title };

export default function ScenariosLayout({ children }: { children: ReactNode }) {
  return (
    <>
      <header className="mb-7">
        <h1 className="text-3xl font-semibold tracking-tight sm:text-4xl">
          {workspacePages.scenarios.title}
        </h1>
        <p className="mt-3 max-w-2xl leading-relaxed text-muted">
          Browse benchmark scenarios by revision and review their expected outcomes.
        </p>
      </header>
      {children}
    </>
  );
}
