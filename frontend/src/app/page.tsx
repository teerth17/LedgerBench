export default function Home() {
  return (
    <main className="mx-auto flex min-h-dvh max-w-5xl items-center px-6 py-16 sm:px-12">
      <div>
        <div aria-hidden="true" className="mb-7 h-1 w-12 rounded-full bg-accent" />
        <h1 className="text-4xl font-semibold tracking-tight sm:text-7xl">
          LedgerBench
        </h1>
        <p className="mt-5 max-w-lg text-lg leading-relaxed text-muted sm:text-xl">
          Reproducible financial-risk benchmarks for AI agents.
        </p>
      </div>
    </main>
  );
}
