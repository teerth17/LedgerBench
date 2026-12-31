"use client";

import { useRouter } from "next/navigation";
import { useTransition } from "react";

export function CatalogUnavailable() {
  const router = useRouter();
  const [retrying, startTransition] = useTransition();

  return (
    <section className="rounded-xl border border-line bg-panel px-6 py-8">
      <div role="status">
        <h2 className="font-semibold text-status-error">Scenario catalog unavailable</h2>
        <p className="mt-2 text-sm leading-relaxed text-muted">
          Check that the API is running with a configured scenario directory.
        </p>
      </div>
      <button
        type="button"
        disabled={retrying}
        onClick={() => startTransition(() => router.refresh())}
        className="mt-4 min-h-11 rounded-lg border border-line px-4 text-sm font-semibold text-accent hover:bg-canvas disabled:cursor-wait"
      >
        {retrying ? "Retrying…" : "Try again"}
      </button>
    </section>
  );
}
