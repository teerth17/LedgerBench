import type { ReactNode } from "react";
import {
  DesktopNavigation,
  WorkspaceBrand,
  WorkspaceHeader,
} from "../../components/workspace/navigation";

export default function WorkspaceLayout({ children }: { children: ReactNode }) {
  return (
    <div className="min-h-dvh lg:grid lg:grid-cols-[15rem_minmax(0,1fr)]">
      <a
        href="#main-content"
        className="sr-only z-30 rounded-md bg-panel px-4 py-2 text-sm font-semibold text-ink focus:not-sr-only focus:fixed focus:top-3 focus:left-3"
      >
        Skip to main content
      </a>
      <aside className="hidden bg-sidebar px-5 py-5 text-white [--focus-ring:var(--color-sidebar-accent)] lg:sticky lg:top-0 lg:block lg:h-dvh lg:overflow-y-auto">
        <div className="mb-7 px-1">
          <WorkspaceBrand />
        </div>
        <DesktopNavigation />
      </aside>
      <div className="min-w-0">
        <WorkspaceHeader />
        <main
          id="main-content"
          tabIndex={-1}
          className="mx-auto max-w-6xl scroll-mt-20 px-5 py-9 sm:px-8 lg:px-10 lg:py-12"
        >
          {children}
        </main>
      </div>
    </div>
  );
}
