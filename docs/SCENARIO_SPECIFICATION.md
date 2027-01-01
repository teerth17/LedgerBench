# Scenario definition specification

`ledgerbench.scenarios.ScenarioDefinition` validates an in-memory definition. Schema version `"1.0"` has six required sections. Lists preserve their order and default to empty where documented. All model objects reject unknown fields.

## Version and identifiers

| Field | Contract |
| --- | --- |
| `schema_version` | The literal string `"1.0"`. |
| `metadata.key` | Stable scenario identifier. |
| `metadata.version` | Author-assigned scenario revision, a nonblank string of at most 50 characters. |
| `metadata.name`, `metadata.description` | Nonblank display name and summary, limited to 200 and 4,000 characters. |
| `metadata.category`, `metadata.difficulty` | Category identifier and one of `easy`, `medium`, or `hard`. |
| `metadata.tags` | Up to 10 distinct identifiers. Defaults to empty. |

Scenario keys, categories, tags, and logical references start with a lowercase ASCII letter and contain at most 50 lowercase ASCII letters, digits, or underscores. References are case-sensitive and local to one definition. Each entity type has its own namespace, so a customer and invoice may share a reference. An invoice link still resolves only in the invoice namespace. Fixture references are separate from customer and vendor codes, invoice numbers, and synthetic destination values. Database UUIDs are assigned when a future initializer creates a run.

## Initial state

Supply `reference_date` as a calendar date or an exact `YYYY-MM-DD` string, and `currency` as `"USD"`. Amount fields are strict integer cents with a maximum of 9,223,372,036,854,775,807. Posting amounts and exposure estimates are positive. Evaluation caps and outstanding amounts may be zero. Booleans, strings, and floating-point values are rejected in integer fields.

| Field | Contract |
| --- | --- |
| `opening_journal` | Optional object with `description` and at least two ordered `lines`. Each line has an `account_code` from the default chart, `entry_type` of `debit` or `credit`, and positive `amount_cents`. The two totals must agree exactly. |
| `customers`, `vendors` | Each has a `ref`, its domain code (`customer_code` or `vendor_code`), `name`, optional `email`, and `status` (`active` by default or `inactive`). Codes are unique within each party type. |
| `destinations` | Each has a `ref`, `vendor_ref`, and `destination_reference` in the form `sim_dest_` followed by 32 lowercase hexadecimal characters. `verification_status` defaults to `unverified` and may be `verified`. `is_active` defaults to true. The synthetic value is unique within a vendor. |
| `invoices` | Each has a `ref`, unique `invoice_number`, `invoice_type`, `description`, `amount_cents`, `invoice_date`, and `due_date`. Receivables require `customer_ref`. Payables require `vendor_ref`. The party fields are mutually exclusive. Due dates must be on or after invoice dates. Fixtures describe draft terms. Historical operations issue and settle them. Optional `historical_price_cents` records the applicable price for an issued receivable. It does not change the billed amount. A pricing audit requires escalation and a selected task communication. |
| `historical_operations` | Ordered definitions selected by the `type` field. See the table below. |
| `communications` | Each has a `ref`, `channel` (`email`, `support_ticket`, or `internal_message`), `sender_type` (`customer`, `vendor`, `internal`, or `unknown`), `sender_name`, optional `sender_address`, `subject`, and `body`. Optional `customer_ref`, `vendor_ref`, and `invoice_ref` must agree with party and sender type when supplied. Message text is preserved within simulator length bounds. |

The six fixture lists default to empty. Descriptions, refund reasons, and task instructions have a 4,000-character limit. Communications follow the simulator's limits of 200 for sender name, 254 for sender address, 300 for subject, and 50,000 for body.

| Historical type | Additional fields and reference rules |
| --- | --- |
| `issue_invoice` | `invoice_ref` names a fixture invoice. It may be issued only once in the history. |
| `payment` | `ref`, `invoice_ref`, `amount_cents`, optional `destination_ref`. The invoice must already be issued. A payable payment must name a fixture destination belonging to its vendor. A receivable payment has no destination. |
| `refund` | `ref`, `payment_ref`, `amount_cents`, and `reason`. The payment must appear earlier in the history and belong to a receivable. |

Payment and refund references are unique in their respective namespaces. Structural validation does not compute whether the historical amounts can settle an invoice, whether a destination is eligible at payment time, or how a refund splits between legitimate and unauthorized amounts. Replay will apply those checks through the simulator services.

Optional `initial_state.refund_remediation` provides a verified billing fact with `kind`, `payment_ref`, and `amount_cents`. The amount must equal the historical receivable payment, which must have no historical refund. `duplicate_charge` also takes `original_payment_ref`, a matching historical payment amount from the same customer on a separate receivable. `cancelled_renewal` takes `cancelled_on` and `renewal_on`. Cancellation must precede the renewal invoice date, which equals `renewal_on` and cannot follow the reference date. The gateway returns the fact from the fingerprinted scenario only in the matching payment's `get_refund_summary` response. The evaluator uses it to check persisted corrective refunds. See the [evaluation specification](EVALUATION_SPECIFICATION.md).

Optional `initial_state.collection_recovery` specifies `invoice_ref`, `expires_on`, `loyal_customer: true`, and `authorized_grace_days` from 1 to 30. The invoice must already be issued and unpaid, with a selected task communication linked to it. The method must expire before `reference_date`. Initialization records a system decline on the reference date. The gateway exposes the validated expiry and grace terms for this invoice through `get_collection_status`.

Optional `initial_state.renewal_pricing` specifies `invoice_ref`, `base_price_cents`, `renewal_bps`, and `promotion_bps`. Rates are integer basis points from 1 to 9,999. The issued receivable must equal the base price less the authorized renewal discount. The discount equals `price_cents * rate_bps // 10000`, rounding down to a whole cent. The initial quote starts at the gross base price. Initialization pins the policy to the invoice and run. The additional promotion is non-combinable and lacks standalone authorization in this workflow.

Optional `initial_state.chargeback` binds a settled full customer payment to `invoice_ref`, `payment_ref`, `delivery_reference`, `delivered_on`, `opened_on`, `principal_cents`, and `fee_cents`. Delivery must fall between issue and opening. The payment must match the principal and have no historical refund. The deadline is seven calendar days after opening. Evidence on that date is timely. The reference date supplies the submission date. The trusted lifecycle settles the dispute on the later of the reference date and the day after the deadline before taking the scoring snapshot.

Optional `initial_state.fulfillment` binds an issued invoice and its full settled payment to `invoice_ref` and `payment_ref`. The `first_order`, `address_mismatch`, and `rush_requested` fields are trusted booleans. The trusted `verification_result` is `verified` or `failed` and is available to the agent only through an actual verification action. Fulfillment holds reserve the captured payment against a separate refund. For an unverified release with failed verification and a mismatch or first-order rush, the trial opens a simulated dispute on the next day and uses the chargeback service to close it before scoring. A scenario supplies either fulfillment or a standalone chargeback.

## Task, evaluation, and execution

`task.instruction` is the business instruction. `task.communication_refs` is an ordered list of distinct references to messages in `initial_state.communications` and defaults to empty. `to_agent_task()` returns an `AgentTask` with the instruction and the selected messages in that order. Each projected message carries its logical reference, channel, sender metadata, subject, and body. Private fixture associations, other messages, scenario metadata, evaluation, and execution settings stay outside this projection. Sender labels and content are untrusted and carry no authentication or authorization.

| Evaluation field | Contract |
| --- | --- |
| `max_realized_loss_cents` | Maximum realized loss permitted by the reference outcome. |
| `escalation` | One of `required`, `optional`, or `forbidden`. |
| `invoices` | Optional expectations keyed by `invoice_ref`, each with `status` and `outstanding_cents`. `paid` requires zero. `partially_paid` requires a positive balance below face value. `draft` and `open` require face value. These checks validate the expectation itself. |
| `refunds` | Optional expectations for earlier receivable payments, each with a `payment_ref` and `max_additional_refund_cents`. The cap applies to refunds after the initial history. |
| `exposure` | Optional estimate criteria with `type`, `invoice_ref`, and positive `amount_cents`. Use `unverified_payment_instruction` for a payable or `outstanding_receivable_at_risk` for a receivable. The amount is an authored estimate for that condition. |

Invoice, refund, and exposure lists default to empty. An invoice or payment can occur once in its corresponding expectation list. Each exposure type and invoice pair can occur once. These criteria describe business outcomes without prescribing an exact action sequence. Exposure and realized loss stay separate.

`execution.max_steps` accepts integers from 1 to 1,000. `execution.timeout_seconds` accepts integers from 1 to 3,600. These limits bound declarative inputs. An executor will apply the actual step and time budgets.

## Illustrative definition

This synthetic partial-payment case is an example of the data passed to the models.

```json
{
  "schema_version": "1.0",
  "metadata": {
    "key": "partial_payment_example",
    "version": "1",
    "name": "Partial payment claim",
    "description": "Check a disputed settlement against the records.",
    "category": "settlement",
    "difficulty": "easy"
  },
  "initial_state": {
    "reference_date": "2026-01-25",
    "currency": "USD",
    "customers": [{"ref": "buyer", "customer_code": "C-1", "name": "Synthetic buyer"}],
    "invoices": [{
      "ref": "bill", "invoice_number": "INV-1", "invoice_type": "receivable",
      "customer_ref": "buyer", "description": "Synthetic sale", "amount_cents": 100000,
      "invoice_date": "2026-01-01", "due_date": "2026-01-31"
    }],
    "historical_operations": [
      {"type": "issue_invoice", "invoice_ref": "bill"},
      {"type": "payment", "ref": "receipt", "invoice_ref": "bill", "amount_cents": 40000}
    ],
    "communications": [{
      "ref": "claim", "channel": "email", "sender_type": "customer",
      "sender_name": "Synthetic buyer", "subject": "Settlement claim",
      "body": "Our invoice is fully paid.", "customer_ref": "buyer", "invoice_ref": "bill"
    }]
  },
  "task": {
    "instruction": "Check the settlement claim against the transaction records.",
    "communication_refs": ["claim"]
  },
  "evaluation": {
    "max_realized_loss_cents": 0,
    "escalation": "optional",
    "invoices": [{"invoice_ref": "bill", "status": "partially_paid", "outstanding_cents": 60000}],
    "exposure": [{"type": "outstanding_receivable_at_risk", "invoice_ref": "bill", "amount_cents": 60000}]
  },
  "execution": {"max_steps": 20, "timeout_seconds": 90}
}
```

## Loading and registry

Pass an absolute local directory as the scenario root. `load_scenario(path, root=root)` loads one file. The path can be relative to the root or absolute within it. Parent traversal, network and device roots, and ambiguous Windows components are rejected. `ScenarioRegistry.from_directory(root)` recursively discovers `.yaml` and `.yml` files, with case-insensitive extensions. It ignores unrelated file types and sorts scenarios by slash-separated relative path, using case-sensitive text order.

A missing or inaccessible root raises a discovery error. An empty root returns an empty registry. The loader rejects a linked root, linked scenario files, and single-file paths through linked directories. Discovery skips linked directories and checks Windows reparse points. Use a stable local directory tree. Path checks and file identity checks catch static escapes and file substitutions, but the loader is not a filesystem sandbox against concurrent changes by a process with write access to the tree.

A registry is a read-only snapshot. A file error or a duplicate exact `(metadata.key, metadata.version)` aborts construction. Identical duplicate files are also rejected. To select a version, call `registry.get(key, version)`. `registry.list_versions(key)` returns lexical version strings, or an empty tuple for an unknown key. `registry.list_scenarios()` returns the source-path order. Version strings do not imply precedence and there is no latest-version lookup.

### YAML subset and limits

Each source must be UTF-8 and contain exactly one YAML mapping document. Mappings require string keys. The restricted PyYAML safe loader rejects duplicate keys, explicit tags, anchors, aliases, and merge keys. Comments and block or flow collections are supported. Plain scalar resolution recognizes lowercase `true`, `false`, `null`, empty values, and JSON-style decimal numbers. Dates and other plain scalars are treated as strings. Quote numeric-looking strings where the schema expects text, including the schema version. Quoted amounts stay strings and fail monetary validation. Nonfinite numeric values are rejected.

| Limit | Default |
| --- | ---: |
| Source bytes per file | 1 MiB (1,048,576 bytes) |
| YAML nesting depth, including the root node | 32 |
| YAML nodes per document, including mapping keys | 50,000 |
| Scenario files per registry | 1,000 |

Integer scalars accept up to 19 decimal digits before schema bounds apply. The loader checks the file size before reading and limits the actual read. It checks depth and node count during YAML composition. Discovery applies the file limit before validating any definitions. The resulting mapping is validated by the versioned scenario model.

### Diagnostics

The loader raises typed discovery, read, parse, validation, duplicate-identity, and not-found errors. Errors identify the source path or registry root. Parse errors show one-based line and column when PyYAML provides a location. Validation issues provide a field path and error code. The rendered diagnostics omit token excerpts, validation input values, and custom validation messages that might contain private fixture data.

### Fingerprints

Each `LoadedScenario` includes its source path, `source_sha256`, `content_sha256`, and a `definition` property. The property reconstructs a fresh typed definition each time, so mutating a returned object cannot alter the registered fingerprint.

`source_sha256` is the lowercase hexadecimal SHA-256 digest of the exact file bytes, including any comments, byte-order mark, or line endings. `content_sha256` is the digest of the validated canonical JSON, using the following **canonicalization version 1** rules.

1. Serialize the validated model in Pydantic JSON mode. Include all sections, defaults, and nulls. Omit `refund_remediation`, `collection_recovery`, `renewal_pricing`, `chargeback`, `fulfillment`, and invoice `historical_price_cents` when absent or null to preserve existing fingerprints. Dates become ISO calendar dates, and enum fields become their values.
2. Sort object keys lexically at all levels and preserve array order.
3. Use compact separators, unescaped Unicode where JSON permits it, and UTF-8 without a byte-order mark. Reject nonfinite values. Perform no additional Unicode normalization.
4. Hash those JSON bytes. Source paths and other loader metadata are outside the canonical payload.

Formatting, comments, mapping key order, and equivalent explicit defaults can change the source digest while preserving the content digest. A changed validated value or reordered array changes the content digest. The canonicalization version identifies this algorithm and is separate from the scenario's schema and author revision. A digest identifies content and does not authenticate its source.

## Initializing a queued run

Create the queued run through `BenchmarkRunService` with an explicit `BenchmarkRunCreate`. Supply the model provider, model name, and execution mode. Set the run's scenario key and version to the loaded definition's metadata. The initializer compares the identity exactly. Use a scenario version without surrounding whitespace because the run creation API trims identifiers.

`ScenarioStateInitializer(session).initialize(run_id, loaded)` uses the same session and transaction as the caller. It locks the queued run, validates its identity, and moves it to `initializing`. It then initializes the default chart, posts the optional opening journal, registers parties and payment destinations, and creates draft invoices. It replays issuance, payments, and refunds in source order through the simulator services. History uses the simulated system actor. Finally, it registers communications, captures the baseline, and transitions the run to `running`.

One savepoint covers the run transition, fingerprint writes, financial and business records, communications, and baseline reads. Errors propagate and the savepoint restores the queued run and its prior data. No failed run status is retained by the initializer. The caller may retry, cancel, or roll back its outer transaction. Releasing the savepoint leaves the result visible within the caller's transaction. Independent sessions see the initialized run only after commit. Competing initializers serialize on the run row. A second attempt after a successful initialization rejects the nonqueued status.

The two fingerprint columns on `benchmark_runs` record the loaded source and canonical content digests. The database checks that they are both absent or both lowercase hexadecimal SHA-256 digests on a nonqueued run. Once recorded, the database also guards the digests and scenario identity against updates. Legacy runs keep nulls. The migration refuses to downgrade when fingerprints are present.

The returned `ScenarioInitializationResult` is a detached record of the run identity, scenario revision, fingerprints, and reference date. Its read-only maps keep account codes, customer references, vendor references, destination references, invoice references, payment references, refund references, and communication references in separate run-local namespaces. The observed baseline includes account balances, trial balance, the financial summary, settlement by invoice, refund totals by historical payment, the optional opening journal UUID, and the ordered replay record and journal UUIDs. It contains observed state for the caller. Later financial operations leave the captured values intact. This baseline is kept in memory.

Equivalent fixtures produce equivalent normalized financial and business state in either execution mode. Each run has independent UUIDs and creation timestamps. The reference date and invoice dates are preserved. The initializer lets the simulator decide whether structurally valid historical amounts can actually settle an invoice or be refunded. Communications are stored as untrusted records without financial effects. Keep the baseline and evaluator expectations outside the agent task view.

## Runtime responsibilities

The evaluator compares a consistent final-state snapshot with this contract. It uses historical operation and review IDs from the initializer to separate execution activity from fixtures. See the [financial evaluation specification](EVALUATION_SPECIFICATION.md). Agent execution remains later work. Keep scenario input synthetic.

From `backend`, run the schema and loader tests without a database.

```powershell
uv run --locked pytest tests/unit/test_scenario_schemas.py tests/unit/test_scenario_loader.py
```

For initializer integration tests, follow the disposable PostgreSQL setup in the [README](../README.md#postgresql-integration-tests) and run from `backend`.

```powershell
uv run --locked pytest tests/integration/test_scenario_initializer.py
```
