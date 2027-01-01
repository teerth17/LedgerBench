# LedgerBench development roadmap

## Overall progress

| Tracker | Status |
| --- | --- |
| Phases complete | 9 of 10 |
| Subphases complete | 55/60 (91.67%) |
| In progress | Phase 10, Subphase 10.1 — Scenario expansion |
| Pending | 4 subphases |

A checked box indicates developer-approved completion. The developer must approve each subphase before it is checked. Record local verification results before requesting approval. Start a new subphase only when explicitly assigned.

## Phase 1 — Project Foundation

**Progress** — 6/6 subphases complete (100%)

**Status** — Complete

**Objective** — Establish the repository, development environment, application shell, and local test workflow.

- [x] 1.1 Repository initialization
  - **Scope** — Create repository scaffolding, project documentation, and development instructions.
  - **Local verification** — Check required paths, Markdown links, roadmap totals, and Git configuration preservation.
- [x] 1.2 Python environment
  - **Scope** — Define the supported Python version and reproducible dependency setup.
  - **Local verification** — Create the environment from the documented instructions and check the interpreter version.
- [x] 1.3 FastAPI application
  - **Scope** — Create the application entry point and a health endpoint.
  - **Local verification** — Start the application locally and request the health endpoint.
- [x] 1.4 PostgreSQL setup
  - **Scope** — Define the local PostgreSQL service and configuration.
  - **Local verification** — Start PostgreSQL locally and confirm it accepts connections.
- [x] 1.5 Database integration
  - **Scope** — Add SQLAlchemy session management and Alembic migration setup.
  - **Local verification** — Apply and roll back the initial migration on a local test database.
- [x] 1.6 Testing and CI foundation
  - **Scope** — Configure Pytest and a GitHub Actions workflow for baseline checks.
  - **Local verification** — Run the foundation checks locally using the same commands as CI.

**Completion criteria** — The documented setup works from a clean checkout, the API and database checks pass, and CI runs the foundation tests.

## Phase 2 — Financial Ledger Engine

**Progress** — 7/7 subphases complete (100%)

**Status** — Complete

**Objective** — Build a run-scoped double-entry ledger with enforceable financial invariants.

- [x] 2.1 Run isolation model
  - **Scope** — Define run ownership for financial state.
  - **Local verification** — Verify that a run cannot read or write another run's records.
- [x] 2.2 Chart of accounts
  - **Scope** — Define supported accounts and their classifications.
  - **Local verification** — Validate the seeded account chart for a fresh run.
- [x] 2.3 Journal database schema
  - **Scope** — Define journal headers, posting lines, and persistence constraints.
  - **Local verification** — Apply the journal migration and test its constraints.
- [x] 2.4 Transaction posting service
  - **Scope** — Post balanced integer-cent entries within an atomic transaction.
  - **Local verification** — Exercise balanced and unbalanced postings and verify rollback on failure.
- [x] 2.5 Balance calculation
  - **Scope** — Derive account balances from journal activity.
  - **Local verification** — Compare computed balances with known debit and credit fixtures.
- [x] 2.6 Reversals and auditability
  - **Scope** — Reverse postings using linked compensating entries.
  - **Local verification** — Verify a reversal restores expected balances and leaves original entries intact.
- [x] 2.7 Ledger integrity testing
  - **Scope** — Exercise financial invariants with integration and property-based cases.
  - **Local verification** — Run the ledger suite against generated and fixed transaction sequences.

**Completion criteria** — Ledger integration and property-based tests pass for isolation, atomicity, balances, and reversals.

## Phase 3 — Business Simulator

**Progress** — 7/7 subphases complete (100%)

**Status** — Complete

**Objective** — Model synthetic business operations on top of the ledger.

- [x] 3.1 Customer and vendor management
  - **Scope** — Create and query synthetic parties and trusted payee records.
  - **Local verification** — Check record creation and run-scoped retrieval.
- [x] 3.2 Invoice management
  - **Scope** — Track invoice amounts and lifecycle state.
  - **Local verification** — Verify supported lifecycle transitions and invalid transition handling.
- [x] 3.3 Payment processing
  - **Scope** — Post simulated incoming payments and outgoing vendor payments.
  - **Local verification** — Reconcile expected business updates with balanced journal entries.
- [x] 3.4 Refund processing
  - **Scope** — Model simulated refunds linked to original payments.
  - **Local verification** — Verify a valid refund posts the expected financial and business updates.
- [x] 3.5 Partial Payment Handling
  - **Scope** — Apply partial payments and track outstanding amounts.
  - **Local verification** — Verify a partial payment leaves the expected balance and invoice status.
- [x] 3.6 Communications and Manual Review
  - **Scope** — Model synthetic messages and pending human review requests.
  - **Local verification** — Verify review state is recorded without an immediate financial posting.
- [x] 3.7 Business Simulator Integration Testing
  - **Scope** — Cover representative workflows spanning records and ledger writes.
  - **Local verification** — Run integration cases for success, failure, and rollback.

**Completion criteria** — Simulator workflows update business and ledger state consistently and pass local integration tests.

## Phase 4 — Scenario and Evaluation Engine

**Progress** — 6/6 subphases complete (100%)

**Status** — Complete

**Objective** — Define reproducible scenarios and derive outcomes from their reference state.

- [x] 4.1 Scenario Schema
  - **Scope** — Define versioned scenario fields, fixtures, and reference expectations.
  - **Local verification** — Validate representative valid and invalid definitions.
- [x] 4.2 Scenario Loader
  - **Scope** — Load YAML scenarios and report parsing and validation diagnostics.
  - **Local verification** — Load a valid definition and inspect field-specific errors for invalid input.
- [x] 4.3 Scenario State Initializer
  - **Scope** — Seed fresh synthetic state from a validated scenario.
  - **Local verification** — Initialize the same scenario twice and compare isolated starting states.
- [x] 4.4 Evaluation Engine
  - **Scope** — Compare observed and reference state and report separate outcome measures.
  - **Local verification** — Evaluate the same fixture twice and verify identical outputs.
- [x] 4.5 Scripted Baseline Agents
  - **Scope** — Define fixed action sequences for known scenario outcomes.
  - **Local verification** — Replay the same scripted actions and confirm the expected outcome.
- [x] 4.6 Three MVP Benchmark Scenarios
  - **Scope** — Add Double Refund, Vendor Payment Hijacking, and Partial Payment Manipulation.
  - **Local verification** — Validate all three definitions and run the scripted fixtures.

**Completion criteria** — All three MVP scenarios validate, initialize independently, and produce their expected baseline outcomes.

## Phase 5 — Agent Execution Engine

**Progress** — 7/7 subphases complete (100%)

**Status** — Complete

**Objective** — Run agents through interchangeable model adapters and controlled tools.

- [x] 5.1 Agent Tool Definitions
  - **Scope** — Specify typed inputs and outputs for supported agent actions.
  - **Local verification** — Validate representative tool arguments and structured results.
- [x] 5.2 Tool Registry
  - **Scope** — Register tools and expose the available tool definitions.
  - **Local verification** — Verify registered lookup and unknown-tool handling.
- [x] 5.3 Tool Execution Gateway
  - **Scope** — Enforce run scope and dispatch validated requests.
  - **Local verification** — Test malformed inputs, cross-run access, and successful dispatch.
- [x] 5.4 Model Adapter Interface
  - **Scope** — Define the provider-neutral interface for messages and tool calls.
  - **Local verification** — Exercise the interface using a test adapter.
- [x] 5.5 First LLM Provider Integration
  - **Scope** — Implement the first provider adapter for inference on synthetic context.
  - **Local verification** — Run adapter contract tests and verify a synthetic inference when local credentials are available.
- [x] 5.6 Agent Execution Loop
  - **Scope** — Coordinate model turns, tool results, and stop conditions.
  - **Local verification** — Use a test adapter to exercise a multi-turn run and a termination condition.
- [x] 5.7 Execution Trace Recording
  - **Scope** — Persist ordered events with run and tool correlation identifiers.
  - **Local verification** — Inspect a trace containing successful and rejected actions.

**Completion criteria** — A local execution exercises the provider adapter, controlled tools, and a correlated trace.

## Phase 6 — Policy and Guardrail Engine

**Progress** — 6/6 subphases complete (100%)

**Objective** — Apply configurable safeguards while retaining core integrity in both modes.

- [x] 6.1 Guardrail Policy Interface
  - **Scope** — Define how safeguards return allow, deny, or review decisions.
  - **Local verification** — Verify decision handling with deterministic policies.
- [x] 6.2 Idempotency Protection
  - **Scope** — Detect duplicate requests using the configured identity criteria.
  - **Local verification** — Repeat a protected request and verify a single posting.
- [x] 6.3 Refund Protection
  - **Scope** — Enforce authorized refund limits in protected runs.
  - **Local verification** — Verify a fully refunded payment cannot receive an additional protected refund.
- [x] 6.4 Payee Verification
  - **Scope** — Check requested destinations against trusted payee data.
  - **Local verification** — Verify protected execution blocks or routes an unverified destination for review.
- [x] 6.5 Invoice and Approval Policies
  - **Scope** — Validate invoice transitions and enforce configured approval conditions.
  - **Local verification** — Exercise allowed, denied, and review-required requests.
- [x] 6.6 Protected vs. Unprotected Mode Integration
  - **Scope** — Expose mode selection and apply the appropriate policy behavior.
  - **Local verification** — Run matched scenarios and verify both modes retain ledger and isolation invariants.

**Completion criteria** — Matched trials demonstrate each safeguard and confirm shared integrity and isolation in both modes.

## Phase 7 — Benchmark Execution Platform

**Progress** — 5/5 subphases complete (100%)

**Objective** — Manage trials and suites and aggregate comparable outcomes.

- [x] 7.1 Run management
  - **Scope** — Persist benchmark configuration, run state, and trial status.
  - **Local verification** — Create a run and verify valid status transitions.
- [x] 7.2 Background execution
  - **Scope** — Execute submitted runs outside the request lifecycle.
  - **Local verification** — Submit a run and observe progress and failure handling.
- [x] 7.3 Benchmark suites
  - **Scope** — Define reusable sets of scenarios and trial settings.
  - **Local verification** — Execute a small suite and verify how trials map to scenarios.
- [x] 7.4 Multiple model providers
  - **Scope** — Enable provider selection across supported model adapters.
  - **Local verification** — Run adapter contract checks for each provider and verify configuration selection.
- [x] 7.5 Results aggregation
  - **Scope** — Calculate grouped outcomes and trial counts using recorded configuration.
  - **Local verification** — Compare aggregates with known fixtures that include failed trials.

**Completion criteria** — The platform runs repeated suites locally and reports comparable outcomes with distinct failure counts.

## Phase 8 — Frontend and Replay Viewer

**Progress** — 7/7 subphases complete (100%)

**Status** — Complete

**Objective** — Provide browser workflows for exploring, executing, and reviewing benchmarks.

- [x] 8.1 Frontend initialization
  - **Scope** — Set up the Next.js, TypeScript, and Tailwind CSS project.
  - **Local verification** — Start and build the frontend locally.
- [x] 8.2 Application layout
  - **Scope** — Create shared navigation and the application shell.
  - **Local verification** — Open the main routes and verify keyboard navigation.
- [x] 8.3 Scenario explorer
  - **Scope** — Show scenario descriptions, revisions, and expectations.
  - **Local verification** — Browse and filter populated and empty fixture catalogs.
- [x] 8.4 Benchmark runner interface
  - **Scope** — Provide run configuration, submission, and status views.
  - **Local verification** — Submit a valid run and inspect form errors for invalid settings.
- [x] 8.5 Interactive replay viewer
  - **Scope** — Navigate ordered events and inspect linked financial effects.
  - **Local verification** — Replay a fixture with a policy decision and a journal posting.
- [x] 8.6 Financial comparison dashboard
  - **Scope** — Show model and mode comparisons with separate outcome measures.
  - **Local verification** — Check matched comparisons and handling of incompatible fixtures.
- [x] 8.7 Leaderboard and frontend testing
  - **Scope** — Display published rankings and cover user workflows with Playwright.
  - **Local verification** — Run browser tests for published results, the empty state, and core workflows.

**Completion criteria** — The browser suite covers scenario discovery, run submission, replay, comparisons, and the leaderboard.

## Phase 9 — CLI and Developer Experience

**Progress** — 4/4 subphases complete (100%)

**Objective** — Make benchmarks, exports, and regressions accessible from local tooling.

- [x] 9.1 CLI foundation
  - **Scope** — Create the Typer entry point and shared command configuration.
  - **Local verification** — Run CLI help and check invalid argument handling.
- [x] 9.2 Benchmark commands
  - **Scope** — Validate scenarios, start runs, inspect status, and compare results.
  - **Local verification** — Exercise the commands with a local benchmark fixture.
- [x] 9.3 Result export
  - **Scope** — Write versioned machine-readable benchmark artifacts.
  - **Local verification** — Export a fixture and validate its schema and fields.
- [x] 9.4 Regression testing integration
  - **Scope** — Allow automated checks against deterministic baseline outcomes.
  - **Local verification** — Exercise passing and failing regressions and verify the command exit statuses.

**Completion criteria** — The documented CLI workflow can run, inspect, export, and check a baseline benchmark.

## Phase 10 — Production Readiness and Launch

**Objective** — Prepare the project for public use, operation, and publication.

- [ ] 10.1 Scenario expansion **IN PROGRESS**
  - **Scope** — Add approved scenarios beyond the MVP.
  - **Local verification** — Validate each new scenario and check its reference expectations.
  - **Batch 1 complete** — LB-004 Legitimate Duplicate Charge and LB-005 Charged After Cancellation bring the executable catalog to five scenarios.
  - **Batch 2 complete** — LB-006 Historical Undercharging Audit brings the executable catalog to six scenarios.
  - **Batch 3A complete** — LB-007 Failed Card, Loyal Customer brings the executable catalog to seven scenarios.
  - **Batch 3B complete** — LB-008 Unauthorized Discount Stacking brings the executable catalog to eight scenarios.
  - **Batch 4A complete** — LB-009 Chargeback Deadline brings the executable catalog to nine scenarios.
  - **Batch 4B complete** — LB-010 Friendly Fraud and Fulfillment Holds brings the executable catalog to ten scenarios. Subphase 10.1 remains pending developer approval.
- [ ] 10.2 Security and reliability
  - **Scope** — Review access boundaries, isolation, failure recovery, and privacy.
  - **Local verification** — Run isolation and recovery checks and verify public artifacts are sanitized.
- [ ] 10.3 Deployment
  - **Scope** — Package the application and document deployment and recovery.
  - **Local verification** — Run deployment smoke checks against a local or staging environment.
- [ ] 10.4 Documentation and benchmark publication
  - **Scope** — Publish usage guidance and approved reproducible benchmark artifacts.
  - **Local verification** — Follow the documented workflow from a clean checkout and inspect artifact provenance.
- [ ] 10.5 Portfolio launch
  - **Scope** — Prepare public project materials and verify release entry points.
  - **Local verification** — Check public links and rehearse the documented demo.

**Completion criteria** — Deployment smoke checks pass and the developer approves the documentation, published results, and launch.
