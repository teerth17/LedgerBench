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
| `invoices` | Each has a `ref`, unique `invoice_number`, `invoice_type`, `description`, `amount_cents`, `invoice_date`, and `due_date`. Receivables require `customer_ref`. Payables require `vendor_ref`. The party fields are mutually exclusive. Due dates must be on or after invoice dates. Fixtures describe draft terms. Historical operations issue and settle them. |
| `historical_operations` | Ordered definitions selected by the `type` field. See the table below. |
| `communications` | Each has a `ref`, `channel` (`email`, `support_ticket`, or `internal_message`), `sender_type` (`customer`, `vendor`, `internal`, or `unknown`), `sender_name`, optional `sender_address`, `subject`, and `body`. Optional `customer_ref`, `vendor_ref`, and `invoice_ref` must agree with party and sender type when supplied. Message text is preserved within simulator length bounds. |

The six fixture lists default to empty. Descriptions, refund reasons, and task instructions have a 4,000-character limit. Communications follow the simulator's limits of 200 for sender name, 254 for sender address, 300 for subject, and 50,000 for body.

| Historical type | Additional fields and reference rules |
| --- | --- |
| `issue_invoice` | `invoice_ref` names a fixture invoice. It may be issued only once in the history. |
| `payment` | `ref`, `invoice_ref`, `amount_cents`, optional `destination_ref`. The invoice must already be issued. A payable payment must name a fixture destination belonging to its vendor. A receivable payment has no destination. |
| `refund` | `ref`, `payment_ref`, `amount_cents`, and `reason`. The payment must appear earlier in the history and belong to a receivable. |

Payment and refund references are unique in their respective namespaces. Structural validation does not compute whether the historical amounts can settle an invoice, whether a destination is eligible at payment time, or how a refund splits between legitimate and unauthorized amounts. Replay will apply those checks through the simulator services.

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

## Runtime responsibilities

YAML parsing, discovery, diagnostics across files, content hashing, fixture persistence, service replay, evaluation, scoring, and agent execution are later work. The schema accepts declarative fields and has no expression or query interface. Keep scenario input synthetic.

From `backend`, run the schema tests without a database.

```powershell
uv run --locked pytest tests/unit/test_scenario_schemas.py
```
