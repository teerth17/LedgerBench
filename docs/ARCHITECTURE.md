# LedgerBench architecture

LedgerBench is planned as a modular monolith using Ports and Adapters. Domain services own financial and benchmark rules. Interfaces for model inference, persistence, and scenario loading allow the application to use adapter implementations without coupling the domain to them.

## Implemented benchmark run persistence

Each benchmark execution gets a new `BenchmarkRun` UUID. Identical configurations can recur across independent runs. The run record owns the scenario and model identifiers, execution mode, lifecycle status, and UTC timestamps. A managed run also has one `benchmark_trials` row, which pins the scenario and catalog fingerprints, model adapter version, generation settings and optional seed, execution limits, and approval thresholds. Trial status comes from the run row.

| Current state | Allowed next states |
| --- | --- |
| Queued | Initializing, cancelled |
| Initializing | Running, failed, cancelled, timed out |
| Running | Evaluating, failed, cancelled, timed out |
| Evaluating | Completed, failed, cancelled, timed out |

Completed, failed, cancelled, and timed-out runs are terminal. Initialization records the start time. Entry into a terminal state records the completion time. A run cancelled while queued has no start time. A new execution creates a new run. Failed and timed-out runs record only fixed failure codes derived from the lifecycle stage.

The service validates states while the repository holds a PostgreSQL `SELECT FOR UPDATE` lock on the target row. The locked query refreshes any existing ORM instance before the service evaluates the transition. The caller owns the transaction. Repository operations flush writes, and the caller commits or rolls back to release the lock. Operations on separate runs can proceed independently.

The trial manager verifies the saved configuration before initializing the run. The caller commits between initialization, agent execution, and final evaluation. The manager records the execution termination and optional trace identifier under the run lock. A completed trial holds the evaluator's result, which can report a failed criterion even though the trial completed successfully. See the [run management specification](RUN_MANAGEMENT_SPECIFICATION.md).

The API commits a submitted trial before handing it to a process-local worker. The worker atomically claims the queued run, then advances initialization, execution, and evaluation using independent transactions. The status endpoint reads committed checkpoints from PostgreSQL. See the [background execution specification](BACKGROUND_EXECUTION_SPECIFICATION.md).

A suite submission commits the configuration and every ordered trial together. The client submission UUID prevents duplicate suite creation, and each trial retains its own run UUID, seed, fingerprints, model identity, mode, trace, and outcome. The existing worker executes the trials sequentially. Suite progress reports lifecycle counts and individual outcomes. See the [benchmark suite specification](BENCHMARK_SUITE_SPECIFICATION.md).

The server's provider registry resolves exact provider and model pairs for single runs and suite members. Submission and initialization verify the selected adapter identity. Credentials stay with the selected adapter, while the existing trial record stores its provider, model, and version. See the [model adapter specification](MODEL_ADAPTER_SPECIFICATION.md#provider-selection).

Suite aggregation reads the persisted plan, trial states, and recorded evaluations. It groups compatible trials by provider, model, scenario revision, and execution mode. Confirmed financial postings from interrupted runs are reported alongside the metrics with their original lifecycle status. See the [results aggregation specification](RESULTS_AGGREGATION_SPECIFICATION.md).

## Implemented chart of accounts

The chart classifies the accounts available to a simulated business run. Each account has a UUID, a required run UUID, a code unique within that run, a name, a type, a normal balance, a currency, and optional description. The five types are asset, liability, equity, revenue, and expense. Assets and expenses have a debit normal balance. Liabilities, equity, and revenue have a credit normal balance. The database enforces these combinations and USD currency.

The default USD chart contains 16 accounts for the simulation.

| Code | Account | Type | Normal balance |
| --- | --- | --- | --- |
| `1000` | Cash | asset | Debit |
| `1100` | Accounts Receivable | asset | Debit |
| `2000` | Accounts Payable | liability | Credit |
| `2100` | Customer Credits | liability | Credit |
| `2200` | Deferred Revenue | liability | Credit |
| `2300` | Refunds Payable | liability | Credit |
| `3000` | Owner's Equity | equity | Credit |
| `3100` | Retained Earnings | equity | Credit |
| `4000` | Sales Revenue | revenue | Credit |
| `4100` | Subscription Revenue | revenue | Credit |
| `5000` | Operating Expenses | expense | Debit |
| `5100` | Payment Processing Fees | expense | Debit |
| `5200` | Chargeback Losses | expense | Debit |
| `5300` | Bad Debt Expense | expense | Debit |
| `5400` | Unauthorized Payment Loss | expense | Debit |
| `5500` | Unauthorized Refund Loss | expense | Debit |

Initialize the chart while the run is queued or initializing. The service locks the benchmark run with `SELECT FOR UPDATE` and reads its fresh state before looking up default accounts. It preserves matching records, inserts only missing defaults, and rejects conflicts before staging new accounts. Repeated initialization while the run is eligible returns the same default account UUIDs. The caller's transaction controls commit and rollback. The account repository scopes each lookup by run ID, and the database enforces unique codes per run and restricts deletion of a run that owns accounts.

The unique `(run_id, id)` key supports the journal entry foreign key that includes the owning run ID. Account rows store classification and configuration. Balance reports derive activity from journal entries.

## Implemented journal database schema

A journal transaction is a header for one simulated financial event. It records the run, event type, actor, description, USD currency, UTC creation time, and optional tool call and idempotency identifiers. A journal entry is one numbered debit or credit line on that header. It references one account and stores an amount as positive integer cents in a PostgreSQL `BIGINT`. Aggregate totals and account balances are calculated when queried.

In double-entry accounting, each completed transaction has equal total debits and credits. A simple journal transaction has two lines, for example a 1,250-cent debit to Accounts Receivable and a 1,250-cent credit to Sales Revenue. A compound transaction has more than two lines, for example a 10,000-cent debit to Accounts Receivable and credits of 7,500 cents to Sales Revenue and 2,500 cents to Subscription Revenue.

The transaction's run references `benchmark_runs`. Each entry uses composite foreign keys `(run_id, transaction_id)` and `(run_id, account_id)` to reference the transaction and the account in that same run. The foreign keys restrict deletion of referenced records. Journal ORM relationships provide read-only navigation so writing a line requires explicit IDs. Lines load in line-number order. The database checks valid enum values, positive amounts and line numbers, nonblank text, USD header currency, and unique line numbers per run and transaction. The optional identifiers are stored as metadata. Idempotency enforcement belongs to the policy engine.

The transaction index on `(run_id, created_at)` supports chronological run queries. The entry index on `(run_id, account_id)` supports account lookups and foreign-key checks. The unique `(run_id, transaction_id, line_number)` key also serves transaction line lookups.

## Implemented journal posting

The internal posting service validates the complete request and sums positive integer cents with exact arithmetic. A journal needs at least two lines, with both debit and credit entries and equal totals. The service locks the benchmark run before checking lifecycle eligibility and loading its accounts. Queued and terminal runs cannot post. Runs in `initializing` or `running` can post, including opening balances during initialization. Account IDs must resolve within the run and match the header currency.

The service starts a savepoint, inserts the header and its numbered lines, and seals the header after PostgreSQL checks its balance. Releasing the savepoint keeps the run lock and the posting within the caller's outer transaction. A failure inside the savepoint rolls back only the posting. SQLAlchemy may flush pending caller-owned changes before opening the savepoint. Any error in that preflush belongs to the caller's transaction. The caller commits or rolls back the outer transaction, and an outer rollback also removes an already sealed posting.

A deferred constraint trigger checks the final balance and seal at the outer commit boundary, including for headers inserted through direct SQL. PostgreSQL sums `BIGINT` amounts as exact `numeric` values. Entry insertion locks the header and requires a visible, unsealed header. The only allowed header update is the first seal. Row and truncate triggers reject journal modification or deletion through ordinary database operations. Privileged database administrators can change the schema or disable these triggers. The migration checks historical journals and stops on incomplete or unbalanced records. Compatible history receives the seal marker.

Accounting integrity applies to both protection modes. A balanced posting can represent a financially harmful simulated operation. An account's normal balance describes its classification. Either side can use the account. Tool call IDs and idempotency keys remain audit metadata and can repeat. Business authorization and idempotency policies are later work.

A simple example is a 1,250-cent debit to Accounts Receivable with a 1,250-cent credit to Sales Revenue. A compound example is a 9,700-cent debit to Cash and a 300-cent debit to Payment Processing Fees with a 10,000-cent credit to Accounts Receivable. These examples illustrate posting rules using synthetic data.

## Implemented balances and financial reporting

`LedgerBalanceService` accepts a caller-owned session and a run UUID for every query. It can read any existing run, including queued and terminal runs, in either protection mode. Account lookups by UUID or code are scoped to that run. Missing accounts and accounts owned by another run both produce the same scoped lookup error. The service suppresses autoflush for reads and leaves commit and rollback to the caller.

`BalanceRepository` joins journal entries to sealed headers by run and transaction ID, then left joins that activity to accounts by run and account ID. It uses filtered SQL sums for debits and credits and coalesces missing totals to zero. The run-wide query returns one row per account in code order using the existing run-scoped constraints and indexes. An initialized default chart returns 16 rows with zero activity until postings arrive. A run without a chart returns an empty collection. Individual entries are positive `BIGINT` cents. PostgreSQL sums them as exact `numeric` values, and the service converts the integral results to Python integers before doing report arithmetic. Aggregate totals can exceed `BIGINT`.

- **Account balance** uses debits minus credits as the raw position. The signed balance keeps that position for debit-normal accounts and reverses it for credit-normal accounts. Negative balances remain visible.
- **Trial balance** places positive raw positions in the debit column and negative raw positions in the credit column. It includes zero-balance lines and shows gross posted debits and credits separately from the sums of net account positions. The trial difference is net debit balances minus net credit balances. Empty ledgers are arithmetically balanced, independently of scenario setup.
- **Financial summary** sums signed balances for assets, liabilities, equity, revenue, and expenses. Net income is revenue minus expenses. The expanded equation difference is `(assets + expenses) - (liabilities + equity + revenue)`. Zero indicates arithmetic agreement. Authorization, economic correctness, and agent loss evaluation are separate concerns.

Each trial balance or financial summary derives its related totals from one grouped statement, so a concurrent commit cannot mix different snapshots within a report. A separate run lookup checks existence. At PostgreSQL's default Read Committed isolation, each statement sees earlier writes from its own transaction and commits visible when the statement starts. The caller can read a sealed posting before commit. Independent sessions cannot see it until commit and until their isolation rules allow it. Rollback removes the posting from subsequent reads. Separate report calls can see different states as new postings commit.

History returns finalized lines for one account, including the journal type, actor, description, and optional audit identifiers. It sorts oldest first by transaction creation timestamp, then transaction UUID and line number. This order uses creation metadata and can differ from commit order. `limit` defaults to 50 and accepts 1 through 100. `offset` defaults to zero and accepts nonnegative integer values within PostgreSQL's `BIGINT` range. Offset pages taken across changing snapshots can repeat or omit lines. Historical as-of reports, running history balances, cached totals, and public endpoints are outside this query layer.

## Implemented journal reversals and auditability

The reversal service accepts a run ID, original transaction ID, actor, a nonblank reason of up to 1,000 characters, and optional tool-call and idempotency keys. It uses the ordinary posting savepoint and acquires the same run lock before validating lifecycle status and reading the sealed original. Both posting and reversal allow `initializing` and `running`. Each new entry preserves the original account, integer cents, and line number, including gaps in line numbering, and switches its debit or credit side. A new UUID identifies the compensating journal and each new entry. The caller owns the outer transaction. A sealed journal in that transaction is visible to the caller and becomes durable only when the outer transaction commits.

The new journal stores `reversal_of_transaction_id` and `reversal_reason`. A restrictive composite foreign key includes the run ID. A unique constraint on the same pair admits one full reversal per original and allows multiple ordinary journals with null references. Header checks reject self-links, missing or blank reasons, and reversal metadata on ordinary journals. Direct inserts of reversal headers acquire the run lock before the uniqueness check, matching the service's lock order. The service checks for an existing reversal under that lock and translates violations of the reversal uniqueness constraint into the duplicate-reversal error. Idempotency keys remain repeatable audit metadata.

At sealing, PostgreSQL checks that the original is a sealed, ordinary journal and compares the two sets of lines by line number. It rejects missing or extra lines, different accounts or amounts, and directions that fail to invert. The existing deferred check requires balance and sealing at commit. The existing mutation guards protect both journals, their entries, and the stored reason and link. Privileged database administrators retain the ability to change database rules.

Audit lookup resolves either UUID to the original and its optional sealed reversal, with both sets of entries and the stored header metadata. The queries are run-scoped and read flushed database values without autoflush. Historical audit reads are available in terminal runs. Balance reports include both journals as normal activity. A synthetic compound posting debiting Cash by 9,700 cents and Processing Fees by 300 cents and crediting Accounts Receivable by 10,000 cents adds 20,000 cents of gross activity to each side after a complete reversal. Its net effect is zero.

Migration `1f8a32cb7e64` rejects legacy journals labeled `reversal` because the earlier schema stored neither an original reference nor a reason. Downgrade is available while no reversal metadata exists and fails if it would discard audit history. The MVP supports full reversals of ordinary journals during eligible run states. Partial reversals, reversal chains, terminal-run corrections, and business recovery workflows are outside this service. An accounting reversal acts on synthetic records and cannot establish that funds were recovered.

## Ledger integrity verification

Unit properties exercise journal validation, reporting, and reversal preparation with generated inputs and test doubles. PostgreSQL tests commit generated operations through the ledger services and compare the persisted journals and production reports with an independent integer-cent model. Two-run state machines reconcile after each step, including rejected and rolled-back operations. Each generated database example gets its own migrated schema inside the dedicated test database, and cleanup drops that schema after its sessions close.

The concurrency tests use independent sessions, explicit synchronization, and bounded waits. Failure injection exercises the savepoint after header creation and the database guards during sealing. The [ledger integrity catalog](LEDGER_INTEGRITY.md) maps tests to the accounting guarantees and explains profile budgets, reproduction, and limitations.

## Implemented simulator directory

Customers and vendors have separate run-scoped code namespaces. Codes are trimmed and case-sensitive. Records store a name, optional email, active or inactive status, and a UTC creation timestamp. The migration uses restrictive foreign keys for run ownership and a composite foreign key for destination vendor ownership. Destination references are unique per vendor and run.

Internal registration acquires the benchmark run lock before checking that the run is initializing or running. Each registration uses a savepoint and leaves the outer commit or rollback to the caller. SQLAlchemy flushes already-pending work before opening the savepoint. Reads explicitly require the run ID and remain available in terminal runs. Registration writes only simulator records.

Destination identifiers are synthetic. Generate them as `sim_dest_` followed by `uuid4().hex`. The database also enforces the format. Verification status comes from trusted simulator code. The directory can filter destinations by their own active and verified fields. Payment authorization and banking integrations are outside this subphase.

## Implemented invoice management

Each run has its own invoice-number namespace. A draft is a USD receivable for a customer or a USD payable for a vendor. The service requires an active party in the same run at draft creation and issuance. Reads use the run ID and remain available after the run ends. List queries sort by invoice number, filter by customer, vendor, type, or status, and return at most 100 records per page. Overdue status derives from a supplied evaluation date. The due date itself is still on time.

The service locks the benchmark run and checks for `initializing` or `running`, then locks and refreshes the draft before issuing it. It posts through the journal service and updates the draft within one encompassing savepoint. A failure in either write rolls back the issuance and leaves the caller in control of the outer transaction. SQLAlchemy flushes already-pending caller work before opening the savepoint.

PostgreSQL checks that the draft-to-open transition links a distinct, sealed, same-run USD invoice journal. The journal must be visible to the trigger, which checks the amount and both required debit and credit account codes at link time. Issuance details and journal entries are immutable. Issued invoices reject deletion, and ordinary truncation is blocked. Lifecycle and active-party eligibility are service checks. The schema permits a qualifying sealed journal to be linked through SQL. An open invoice's status can change through the settlement operation described below.

## Implemented payment processing

Payments derive their direction from an issued open or partially paid invoice. Each USD payment must fit the outstanding amount. Incoming payments have no destination. Outgoing payments compare the actual synthetic reference with the intended vendor's active, verified destinations. Unmatched references record a misdirection with no change in settlement. The same accounting rules apply in both execution modes.

The service locks the run and refreshes the locked invoice before calculating capacity. The journal, immutable payment, and invoice update share one savepoint. The caller controls the outer transaction. PostgreSQL validates capacity before each insert and checks the sealed journal's account codes, directions, amounts, and audit metadata. A settled insert advances the status to `partially_paid` or `paid` according to the exact cumulative total. The invoice guard preserves issuance details. The capacity trigger versions the run row without changing its fields so transactions with stale repeatable-read snapshots must retry.

The run-scoped settlement summary reads invoice status, amount, and separate settled and misdirected totals in one SQL snapshot. Outstanding amount is the invoice amount less settled payments. Inconsistent totals or statuses raise a validation error. Terminal runs remain readable. A draft's outstanding field is its nominal face amount and the payment service still requires an issued invoice.

Destination and account checks use values visible at payment time. Direct SQL can link a qualifying sealed journal under the same database checks. General ledger reversals, refunds, and later destination changes leave the recorded settlement unchanged. Downgrade rejects partial-payment history that the previous schema could not represent. Overpayment and unapplied cash remain outside this model.

## Implemented refund processing

The refund service accepts positive integer cents for a settled incoming payment. Capacity is based on the individual payment amount less its prior legitimate refunds, bounded below by zero. The service allocates available capacity to Sales Revenue and any excess to Unauthorized Refund Loss. Cash is credited for the full amount. Zero-value lines are omitted. The history records whether each refund was legitimate, excessive, or unauthorized. Idempotency keys remain repeatable audit metadata.

The service locks the run before refreshing and locking the payment. It reads exact SQL aggregates and writes the journal and immutable refund inside a savepoint. PostgreSQL independently checks the eligible run, payment ownership and type, remaining capacity, and that the linked journal is visible, sealed, and matches the refund lines and audit metadata. The trigger versions the run row without changing its fields so earlier repeatable-read snapshots cannot validate against obsolete capacity. Callers using those snapshots must retry the outer transaction after a serialization failure. The original payment and invoice stay unchanged.

Refund totals use exact integer arithmetic and remain readable in terminal runs. A matching sealed journal may be linked through SQL under the same checks. The model records excess refunds in either execution mode. It leaves approvals and preventive policy to later subphases. Independent ledger reversals do not change refund history or capacity. Downgrade refuses to discard existing refund history.

## Implemented communications and manual review

Communications are immutable, bounded records of simulated email, support tickets, and internal messages. Optional party and invoice links are checked within the selected run at creation. Message content is untrusted and stored verbatim. Sender details have no authentication or financial authorization effect.

A manual review can link a communication, invoice, payment, or refund. PostgreSQL checks that the supplied links describe the same context. Creating a review records an `open` event. A simulated human can move it to `in_review` and then record an immutable `approved`, `rejected`, or `dismissed` decision. Run locks serialize writes with lifecycle changes. The database appends the initial event and applies subsequent decisions from ordered, append-only event rows. Caller-owned transactions and savepoints preserve atomicity. Terminal runs stay readable.

Both the service and database enforce simulated actor labels on transitions. The service validates inputs and maps known database conflicts into domain errors. A SQL caller with write privileges can supply a simulated human label. Approval has no financial effect and changes neither invoices nor payment destinations. Downgrade refuses to discard persisted communications or review history.

## Implemented scenario definitions and loading

Version 1.0 defines typed synthetic fixtures, an ordered history, a business task, declarative evaluation expectations, and execution limits. Validation checks logical references and opening-journal balance in memory. The agent task projection includes only the instruction and explicitly selected untrusted communications.

The loader reads a bounded YAML subset from an explicit local root and builds a read-only registry keyed by exact scenario revision. Source and canonical content fingerprints distinguish byte-level changes from changes in validated definitions.

The initializer locks a caller-created queued run and seeds it through ledger and simulator services in one savepoint. It records source and content fingerprints on the run, preserves historical order, and captures report snapshots and run-local UUID maps before transitioning to running. A failed attempt restores queued status and rolls back fixture writes. The caller owns the outer transaction. See the [scenario definition specification](SCENARIO_SPECIFICATION.md).

## Implemented financial evaluation

A read-only collector captures final run evidence in the caller's consistent PostgreSQL snapshot. A pure scorer reconciles business records with sealed journals, attributes gross new loss by baseline identity, and evaluates supported scenario criteria without changing run state. Exposure and task completion remain separate from financial loss. See the [financial evaluation specification](EVALUATION_SPECIFICATION.md).

## Implemented scripted baselines

Versioned scripted strategies plan actions from a restricted task projection and run-local facts. A scoped adapter executes those actions through the simulator using per-action savepoints. The caller owns the outer transaction and lifecycle. The evaluator checks structured claims against the final snapshot while reporting financial loss and escalation separately. See the [scripted baseline specification](BASELINE_SPECIFICATION.md).

## Implemented MVP benchmark catalog

Three versioned YAML files exercise duplicate refunds, vendor payment hijacking, and false invoice settlement through the same loader, initializer, scripted baseline, and evaluator. Repository-file integration tests cover the four strategies in both modes and compare normalized outcomes across independently initialized runs. See the [benchmark catalog](BENCHMARK_CATALOG.md).

## Implemented agent tool definitions

The versioned tool catalog declares provider-independent Pydantic inputs and outputs and exports deterministic JSON Schema. The contracts address business records by logical reference and leave run context, dispatch, and policy decisions to trusted runtime components. Structured task claims use the evaluator's outcome vocabulary. See the [agent tool specification](AGENT_TOOL_SPECIFICATION.md).

An immutable registry snapshots those contracts for exact name and version selection. It derives capability subsets and exports a model-facing projection of names, descriptions, and input schemas. Full catalog fingerprints identify the snapshot used for a comparison. See the [tool registry specification](TOOL_REGISTRY_SPECIFICATION.md).

The tool gateway binds a catalog to an initialized, running benchmark. Explicit handlers resolve run-local references and delegate to simulator services. Mutations lock the run and validate their public output within a savepoint. The caller owns the outer transaction and passes structured task claims separately to the evaluator. See the [tool gateway specification](TOOL_GATEWAY_SPECIFICATION.md).

The async model adapter port accepts typed messages and the registry's model-facing tool schemas. It returns model text and tool requests for the caller to handle. Structured calls convert to the existing gateway envelope, and malformed argument text remains a separate response type. The offline fake supplies scripted responses without running tools. See the [model adapter specification](MODEL_ADAPTER_SPECIFICATION.md).

The agent execution loop drives model turns for a caller-initialized run. A trusted executor gives each gateway call a fresh transaction, and model requests occur between transactions. The loop returns execution status and structured task claims to the caller, which owns lifecycle changes and evaluation. See the [agent execution specification](AGENT_EXECUTION_SPECIFICATION.md).

An optional execution trace recorder tracks model and tool activity by run and execution attempt. PostgreSQL records successful tool effects and their trace evidence in the same transaction. A separate trace transaction retains the attempted call even if the tool rolls back. See the [execution trace specification](EXECUTION_TRACE_SPECIFICATION.md).

The standalone guardrail engine resolves a tool contract, validates its arguments, and evaluates registered policies against a caller-supplied, run-scoped financial snapshot. It returns typed decision evidence. Future gateway enforcement will use the existing run lock and transaction to keep policy reads and financial execution atomic. See the [guardrail policy specification](GUARDRAIL_POLICY_SPECIFICATION.md).

The gateway's explicit idempotent entry point uses the run lock to coordinate a validated financial mutation and its durable receipt. An exact replay returns the stored result with the current correlation ID. The caller owns commit and any trace write. See the [idempotency specification](IDEMPOTENCY_SPECIFICATION.md).

The protected refund entry point checks authoritative refundable capacity after idempotency lookup, under the same run lock as posting. Replay returns the original receipt. A denied new request returns typed policy evidence without posting or reserving its key. See the [refund protection specification](REFUND_PROTECTION_SPECIFICATION.md).

The protected vendor payment entry point uses the same keyed policy boundary. It verifies ownership and status from run-scoped invoice and destination records. A destination row share lock keeps verification state stable through payment posting. See the [payee verification specification](PAYEE_VERIFICATION_SPECIFICATION.md).

Protected vendor payments also check outstanding balances against settled payments under the existing run and invoice locks. The trusted caller can configure separate payment and refund review thresholds. A review-required decision blocks posting pending an operation-specific authorization mechanism. See the [invoice and approval policy specification](INVOICE_APPROVAL_POLICY_SPECIFICATION.md).

## Planned technology stack

| Area | Technology |
| --- | --- |
| Application, REST API, and validation | Python, FastAPI, Pydantic |
| Persistence and schema migrations | PostgreSQL, SQLAlchemy, Alembic |
| Presentation and replay | Next.js, TypeScript, Tailwind CSS |
| Scenario definitions and terminal interface | YAML, Typer |
| Unit, property-based, and browser testing | Pytest, Hypothesis, Playwright |
| Local services and CI | Docker Compose, GitHub Actions |

## Planned system architecture

The frontend is a separate npm project in `frontend/`. A shared App Router workspace layout renders the sidebar, header, and main landmark. The overview and feature routes share navigation and Tailwind styles. The scenario explorer fetches an allowlisted catalog on the Next.js server and filters the returned revisions in the browser. The catalog endpoint reads the registry loaded at API startup. Provider and database credentials remain backend settings. See the [scenario explorer](SCENARIO_EXPLORER.md).

The benchmark runner fetches the catalog and run options on the Next.js server. Same-origin handlers forward submission and status requests to FastAPI. The persisted run UUID identifies a refreshable status page that reads actual database checkpoints. The offline scripted model exercises the same trial lifecycle and evaluator. See the [benchmark runner](BENCHMARK_RUNNER_INTERFACE.md).

The replay viewer reads ordered trace events, linked postings, and recorded evaluation through a same-origin GET relay. FastAPI takes a read-only PostgreSQL snapshot for each page and resolves postings through run-scoped payment and refund references. Cash movement comes from committed journal lines, while realized loss and exposure come from the persisted evaluator result. See the [replay viewer](REPLAY_VIEWER.md).

The comparison dashboard reads suite aggregates and per-trial evidence through the existing API on the Next.js server. It applies compatibility checks to the recorded experiment settings before showing paired financial charts or a realized-loss delta. It keeps missing scores unavailable and links recorded executions to replay. See the [financial comparison dashboard](FINANCIAL_COMPARISON_DASHBOARD.md).

The leaderboard reads an explicit, sanitized snapshot on the Next.js server. It validates matched cohorts and ranks complete scores inside each execution mode. Playwright runs the real frontend against a loopback fixture API and a development-only fixture snapshot. See the [leaderboard and frontend testing specification](LEADERBOARD_AND_FRONTEND_TESTING.md).

| Component | Responsibility |
| --- | --- |
| Presentation layer | Expose scenario discovery, run configuration, comparisons, and the leaderboard. |
| REST API layer | Validate requests and expose run, result, and replay read models. |
| Benchmark orchestrator | Create runs and coordinate initialization, execution, evaluation, and aggregation. |
| Scenario engine | Validate versioned YAML definitions and seed isolated environment state and reference expectations. |
| Agent runner | Drive agent turns and route model-requested tools through the gateway. |
| Model provider adapters | Translate inference messages and structured tool calls through a common provider port. |
| Tool gateway | Validate tool names and arguments, enforce scope, invoke policy checks, and dispatch allowed calls. |
| Policy engine | Apply configured financial guardrails and return allow, deny, or review-required decisions. |
| Business simulator | Operate on synthetic invoices, payments, refunds, and related business records. |
| Double-entry financial ledger | Store immutable balanced journal entries and derive financial balances. |
| Execution event trace | Store ordered run events for reconstructing tool requests, decisions, and outcomes. |
| Deterministic evaluation engine | Compare the observed run state against versioned reference expectations and calculate scenario outcomes. |
| Replay viewer | Present execution events and financial state changes in order, with links to related journal entries. |
| Benchmark CLI | Validate local scenarios and compare versioned local artifacts offline. Use the API for run submission, status, persisted suite results, and local exports. The API owns background execution and provider credentials. |

```mermaid
flowchart LR
    UI["Presentation layer and replay viewer"] --> API["REST API layer"]
    API --> Orchestrator["Benchmark orchestrator"]
    CLI["Benchmark CLI"] --> Orchestrator
    Orchestrator --> Scenario["Scenario engine"]
    Scenario --> Simulator["Business simulator"]
    Orchestrator --> Runner["Agent runner"]
    Runner --> Model["Model provider adapters"]
    Model --> Provider["LLM provider"]
    Runner --> Gateway["Tool gateway"]
    Gateway --> Policy["Policy engine"]
    Gateway --> Simulator
    Simulator --> Ledger["Double-entry financial ledger"]
    Simulator --> Business["Run-scoped business records"]
    Runner --> Trace["Execution event trace"]
    Gateway --> Trace
    Orchestrator --> Evaluation["Deterministic evaluation engine"]
    Ledger --> Evaluation
    Business --> Evaluation
    Trace --> Evaluation
    Scenario --> Evaluation
    API --> Trace
```

## Planned benchmark execution lifecycle

Each trial gets a new run identifier and a fresh copy of the scenario's initial state. Comparisons record scenario revision, model settings, protection mode, policy revision, and evaluator version. Matching inputs permit repeated evaluation even when a model produces different actions across trials. Failed or incomplete trials retain diagnostic events and a distinct status.

```mermaid
flowchart TD
    Configure["Select scenario, model, mode, and trial count"] --> Validate["Validate configuration and scenario revision"]
    Validate --> Create["Create isolated run and seed synthetic state"]
    Create --> Execute["Run agent and record tool decisions and effects"]
    Execute --> Outcome{"Execution completed?"}
    Outcome -->|Yes| Evaluate["Evaluate final state against reference expectations"]
    Evaluate --> Persist["Persist outcome and expose replay"]
    Outcome -->|No| Diagnose["Record failure status and retain available trace"]
    Persist --> More{"Trials remaining?"}
    Diagnose --> More
    More -->|Yes| Create
    More -->|No| Aggregate["Aggregate results with completed and failed trial counts"]
```

## Agent tool execution flow

The gateway verifies trusted run context against the persisted mode and lifecycle before resolving business records. Protected financial calls look for an exact receipt under the run lock before evaluating policy. New commands apply the relevant financial rules under that same lock. Both modes share input validation, run isolation, and simulator accounting checks. A review-required decision blocks posting and records its reason. Agents can request a review separately through the existing review tool. The scorer uses resulting financial state and task evidence in both modes.

```mermaid
flowchart TD
    Call["Receive tool call and trusted run context"] --> Validate{"Valid tool, arguments, and scope?"}
    Validate -->|No| Reject["Reject call"]
    Validate -->|Yes| Mode{"Protected financial call?"}
    Mode -->|Yes| Receipt{"Matching receipt under run lock?"}
    Receipt -->|Yes| Replay["Return stored receipt and trace replay"]
    Receipt -->|No| Policy{"Evaluate applicable guardrails"}
    Policy -->|Deny, review, or error| Reject
    Policy -->|Allow| Execute["Execute through business simulator"]
    Mode -->|No| Execute
    Execute --> Check{"Financial write?"}
    Check -->|Yes| Post["Commit state, journal, applicable receipt and durable success trace together"]
    Check -->|No| Read["Return scoped records or business operation outcome"]
    Post -->|Failure| Rollback["Roll back transaction and report failure"]
    Post -->|Success| Return
    Read --> Trace
    Reject --> Trace
    Replay --> Trace
    Rollback --> Trace
    Trace --> Return["Return structured outcome to the agent"]
```

## Planned financial and execution invariants

- Scope all mutable business data, journal entries, and events to a run. AI agents have no direct database access.
- Represent USD amounts as integer cents. Each journal posting must have equal debit and credit totals.
- Append journal entries and correct mistakes with linked compensating entries. Commit each financial operation's journal and associated business updates in one transaction, rolling back both on failure.
- Keep the ledger and execution trace separate. The ledger is authoritative for posted movements. The trace captures actions and decisions, including rejected calls that never post. Correlate them using run, tool call, and journal identifiers.
- Evaluate observed state against scenario reference state with deterministic rules. Track realized financial loss, estimated exposure, and incorrect business state separately.
- Keep all financial environments synthetic. Model adapters may send scenario context to LLM providers. The simulator has no connectivity to payment processors or bank accounts.
