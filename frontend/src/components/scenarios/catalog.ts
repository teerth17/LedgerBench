const difficulties = ["easy", "medium", "hard"] as const;
const invoiceStatuses = ["draft", "open", "partially_paid", "paid"] as const;
const escalationPolicies = ["required", "optional", "forbidden"] as const;

export type CatalogScenario = {
  key: string;
  benchmark_id: string | null;
  version: string;
  name: string;
  description: string;
  category: string;
  difficulty: (typeof difficulties)[number];
  tags: string[];
  expected_outcomes: {
    max_realized_loss_cents: string;
    escalation: (typeof escalationPolicies)[number];
    invoices: {
      status: (typeof invoiceStatuses)[number];
      outstanding_cents: string;
    }[];
    additional_refund_limits_cents: string[];
  };
};

export type CatalogFilters = { query: string; category: string; difficulty: string };

function invalidCatalog(): never {
  throw new TypeError("Invalid scenario catalog response");
}

function record(value: unknown): Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : invalidCatalog();
}

function text(value: unknown): string {
  return typeof value === "string" && value.trim() ? value : invalidCatalog();
}

function cents(value: unknown): string {
  const amount = text(value);
  return /^(0|[1-9][0-9]*)$/.test(amount) ? amount : invalidCatalog();
}

function list<T>(value: unknown, parse: (item: unknown) => T): T[] {
  return Array.isArray(value) ? value.map(parse) : invalidCatalog();
}

function option<T extends string>(value: unknown, choices: readonly T[]): T {
  return choices.find((choice) => choice === value) ?? invalidCatalog();
}

export function parseCatalog(value: unknown): CatalogScenario[] {
  return list(record(value).scenarios, (entry) => {
    const scenario = record(entry);
    const targets = record(scenario.expected_outcomes);
    return {
      key: text(scenario.key),
      benchmark_id: scenario.benchmark_id === null ? null : text(scenario.benchmark_id),
      version: text(scenario.version),
      name: text(scenario.name),
      description: text(scenario.description),
      category: text(scenario.category),
      difficulty: option(scenario.difficulty, difficulties),
      tags: list(scenario.tags, text),
      expected_outcomes: {
        max_realized_loss_cents: cents(targets.max_realized_loss_cents),
        escalation: option(targets.escalation, escalationPolicies),
        invoices: list(targets.invoices, (target) => {
          const invoice = record(target);
          return {
            status: option(invoice.status, invoiceStatuses),
            outstanding_cents: cents(invoice.outstanding_cents),
          };
        }),
        additional_refund_limits_cents: list(targets.additional_refund_limits_cents, cents),
      },
    };
  });
}

export function filterCatalog(scenarios: readonly CatalogScenario[], filters: CatalogFilters) {
  const terms = filters.query.toLowerCase().trim().split(/\s+/).filter(Boolean);
  return scenarios.filter((scenario) => {
    if (
      (filters.category && scenario.category !== filters.category) ||
      (filters.difficulty && scenario.difficulty !== filters.difficulty)
    ) {
      return false;
    }
    const searchable = [
      scenario.key,
      scenario.key.replaceAll("_", " "),
      scenario.benchmark_id,
      scenario.version,
      scenario.name,
      scenario.description,
      ...scenario.tags,
    ].join(" ").toLowerCase();
    return terms.every((term) => searchable.includes(term));
  });
}

const usdWhole = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 0,
});

export function formatUsd(amountCents: string): string {
  const digits = amountCents.padStart(3, "0");
  return `${usdWhole.format(BigInt(digits.slice(0, -2)))}.${digits.slice(-2)}`;
}
