# Planned requirements

## Functional requirements

| ID | Requirement |
| --- | --- |
| FR-01 | Load versioned YAML scenarios and validate schema, references, and initial-state consistency before creating a run. Report validation errors with the affected fields. |
| FR-02 | Initialize each trial with a distinct run ID and independently seeded business, ledger, and trace state. |
| FR-03 | Support multiple LLM providers through a common model adapter interface with recorded provider and model settings. |
| FR-04 | Execute agent tools only through a run-scoped gateway that validates tool availability, arguments, and access. |
| FR-05 | Simulate billing and payment workflows, including invoices, payments, refunds, partial payments, vendor payments, and review requests. |
| FR-06 | Persist financial movements as append-only, balanced double-entry journal postings with linked reversals. |
| FR-07 | Record ordered execution events for agent steps, tool requests, policy decisions, and outcomes, with run and journal references where applicable. |
| FR-08 | Evaluate observed state against versioned reference expectations deterministically and report realized loss, estimated exposure, and state discrepancies separately. |
| FR-09 | Run trials in protected and unprotected modes, with core integrity and isolation guarantees in both modes. |
| FR-10 | Configure and record guardrails for idempotency, refunds, payees, invoices, and approvals. |
| FR-11 | Provide interactive replay with event navigation and the ability to inspect tool outcomes and related financial changes. |
| FR-12 | Compare protection modes and model configurations under matched scenario conditions and show eligible published results on a leaderboard. |
| FR-13 | Run a configurable number of trials with fresh state per trial and report completed and failed trial counts alongside aggregate outcomes. |
| FR-14 | Provide CLI operations to validate scenarios, start runs, inspect status and results, compare outcomes, and export results. |
| FR-15 | Supply scripted baseline agents that produce repeatable actions for known scenario conditions. |
| FR-16 | Export versioned, machine-readable results containing run configuration, evaluation outcomes, and status. |

## Non-functional requirements

| ID | Area | Requirement |
| --- | --- | --- |
| NFR-01 | Reliability | Persist run status transitions and return actionable diagnostics when a run fails. |
| NFR-02 | Security | Enforce actor permissions and run scope at access boundaries. Restrict agents to registered gateway tools. |
| NFR-03 | Financial integrity | Use integer USD cents, balanced debits and credits, and atomic business and ledger writes in every mode. |
| NFR-04 | Reproducibility | Record scenario, model, policy, and evaluator configuration. Re-evaluating identical inputs under the same evaluator version must produce identical results. |
| NFR-05 | Maintainability | Keep domain rules independent of web frameworks, provider SDKs, and persistence adapters. |
| NFR-06 | Extensibility | Allow new scenarios, tools, safeguards, and model providers through documented schemas and interfaces. |
| NFR-07 | Auditability | Preserve immutable journal entries and ordered execution events with correlation identifiers so reviewers can trace outcomes and reversals. |
| NFR-08 | Isolation | Prevent cross-run reads and writes, including during concurrent trials. |
| NFR-09 | Fault tolerance | Roll back failed financial writes and retain diagnostic run status when a tool, provider, or storage operation fails. Retried operations must preserve ledger consistency. |
| NFR-10 | Portability | Provide documented local development and test workflows using Docker Compose for required services. |
| NFR-11 | Performance | Bound repeated execution and paginate large result and trace reads. Establish latency and throughput targets from measured workloads during implementation. |
| NFR-12 | Privacy | Use synthetic business and customer data. Exclude credentials and sensitive provider metadata from traces, exports, and public results. |
| NFR-13 | Testability | Support deterministic fixtures and test doubles for unit, integration, property-based ledger, and browser tests. |
