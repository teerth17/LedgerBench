"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useRef } from "react";
import { workspaceNavigation, workspacePages } from "./pages";

export function WorkspaceBrand() {
  return (
    <Link
      href={workspacePages.overview.href}
      className="inline-flex items-center gap-2.5 rounded-md font-semibold tracking-tight"
    >
      <span
        aria-hidden="true"
        className="grid size-8 place-content-center gap-0.75 rounded-lg bg-accent"
      >
        <span className="h-0.5 w-4 rounded-full bg-white" />
        <span className="h-0.5 w-3 rounded-full bg-white" />
        <span className="h-0.5 w-2 rounded-full bg-white" />
      </span>
      LedgerBench
    </Link>
  );
}

function WorkspaceLinks({
  pathname,
  onNavigate,
}: {
  pathname: string;
  onNavigate?: (href: string) => void;
}) {
  return (
    <nav aria-label="Primary navigation">
      <ul className="space-y-1">
        {workspaceNavigation.map(({ href, title }) => (
          <li key={href}>
            <Link
              href={href}
              aria-current={pathname === href ? "page" : undefined}
              onNavigate={onNavigate ? () => onNavigate(href) : undefined}
              className="block rounded-lg border-l-2 border-transparent px-3.5 py-2.5 text-sm font-medium leading-6 text-sidebar-muted hover:bg-sidebar-hover hover:text-white aria-[current=page]:border-sidebar-accent aria-[current=page]:bg-sidebar-current aria-[current=page]:text-white"
            >
              {title}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}

export function DesktopNavigation() {
  return <WorkspaceLinks pathname={usePathname()} />;
}

function focusMainContent() {
  document.getElementById("main-content")?.focus({ preventScroll: true });
}

export function WorkspaceHeader() {
  const pathname = usePathname();
  const current = workspaceNavigation.find((page) => page.href === pathname);
  const disclosure = useRef<HTMLDetailsElement>(null);
  const summary = useRef<HTMLElement>(null);
  const focusAfterNavigation = useRef(false);

  useEffect(() => {
    const menu = disclosure.current;
    const focusWasInMenu = menu?.open && menu.contains(document.activeElement);
    if (menu) menu.open = false;
    if (focusAfterNavigation.current || focusWasInMenu) {
      focusAfterNavigation.current = false;
      focusMainContent();
    }
  }, [pathname]);

  function navigate(href: string) {
    if (disclosure.current) disclosure.current.open = false;
    if (href === pathname) {
      focusMainContent();
    } else {
      focusAfterNavigation.current = true;
    }
  }

  return (
    <header className="border-b border-line bg-panel lg:sticky lg:top-0 lg:z-10">
      <div className="relative mx-auto max-w-6xl px-5 py-3 sm:px-8 lg:hidden">
        <div className="absolute top-3 left-5 flex h-11 items-center sm:left-8">
          <WorkspaceBrand />
        </div>
        <details
          ref={disclosure}
          className="group"
          onKeyDown={(event) => {
            if (event.key === "Escape" && event.currentTarget.open) {
              event.preventDefault();
              event.currentTarget.open = false;
              summary.current?.focus();
            }
          }}
        >
          <summary
            ref={summary}
            className="ml-auto flex min-h-11 w-fit cursor-pointer list-none items-center gap-2 rounded-lg border border-line px-3 text-sm font-medium text-ink hover:bg-canvas [&::-webkit-details-marker]:hidden"
          >
            Menu
            <span
              aria-hidden="true"
              className="mb-1 size-1.5 rotate-45 border-r border-b border-muted group-open:mb-0 group-open:-rotate-135"
            />
          </summary>
          <div className="mt-3 rounded-xl bg-sidebar p-2.5 [--focus-ring:var(--color-sidebar-accent)]">
            <WorkspaceLinks pathname={pathname} onNavigate={navigate} />
          </div>
        </details>
      </div>
      <div className="mx-auto hidden min-h-16 max-w-6xl items-center justify-between gap-4 px-10 lg:flex">
        <p className="flex items-center gap-3 text-sm text-muted">
          Workspace
          {current && (
            <>
              <span aria-hidden="true">/</span>
              <span className="font-medium text-ink">{current.title}</span>
            </>
          )}
        </p>
        <p className="rounded-full bg-status-info-surface px-3 py-1 text-xs font-semibold text-status-info">
          Simulation workspace
        </p>
      </div>
    </header>
  );
}
