# Business simulator integrity testing

The [PostgreSQL workflow suite](../backend/tests/integration/test_business_simulator_integrity.py) exercises the actual simulator and ledger services in isolated migrated schemas. The main workflows run in both execution modes. Component tests still cover detailed invalid inputs, raw SQL constraints, and posting failure modes. The [ledger integrity catalog](LEDGER_INTEGRITY.md) covers the underlying accounting guarantees.

## Business invariants

| Invariant | Workflow coverage |
| --- | --- |
| A refund consumes capacity on its individual incoming payment. A refund after capacity reaches zero records unauthorized refund loss. Refunds preserve the original payment and invoice settlement. | `test_duplicate_refund_workflow`, `test_combined_workflow_reconciles_exact_balances`, `test_concurrent_settlement_refund_and_review_keep_one_consistent_history` |
| A verified vendor payment reduces the payable. A misdirected payment reduces cash and records loss while leaving the obligation outstanding. | `test_vendor_destination_hijacking_workflow`, `test_combined_workflow_reconciles_exact_balances` |
| Only settled payments reduce outstanding amounts. A false settlement message and a review leave a partially paid invoice and its receivable unchanged. | `test_false_invoice_settlement_workflow` |
| Messages and review decisions leave business obligations and the ledger unchanged. The audit records creation, review start, and one terminal decision. | All three flagship workflows and the combined workflow |
| Identical business references can exist in separate runs. Foreign invoice, payment, refund, party, and review associations cannot drive a write in another run. | `test_independent_runs_reuse_references_and_reject_foreign_writes` |
| Independent readers see only committed work. An injected post-flush failure leaves the outer transaction usable. Caller savepoints and rollback cover business records, journals, and audit events together. | `test_caller_transactions_isolate_work_and_recover_from_flushed_failure` |
| Concurrent writes preserve exact settlement and refund capacity and record a single review resolution. Mutations waiting behind cancellation are rejected, while terminal history remains readable. | `test_concurrent_settlement_refund_and_review_keep_one_consistent_history`, `test_lifecycle_transition_serializes_with_mutation_and_leaves_terminal_reads` |

Concurrency tests prove that the second PostgreSQL session is waiting on the first transaction before releasing the run lock. Session statements and test coordination have bounded waits. The workflow reference ledger records expected account codes, sides, amounts, and journal associations independently of production reporting.

## Database and service guarantees

PostgreSQL enforces run-scoped foreign keys, invoice settlement and refund capacity rules, sealed journal associations and balancing, immutable financial history, and ordered review events. Related write triggers check eligible run status and enforce their respective integrity rules for ordinary SQL writers. The simulator services derive payment direction, destination outcome, and refund split, and the database validates those financial results independently. Services also provide typed requests and snapshots, run-first locking, domain errors, and savepoints. The caller controls which domain operations share a transaction and when they commit.

Sender and actor labels describe simulated inputs. Database write privileges can supply a simulated human label. A review does not authenticate a message or execute a financial action. Associations are checked when recorded. Configurable guardrails, workflow orchestration, real payment integrations, and scoring are deferred. The review branches explicitly stop before attempting another financial action. Both execution modes use the same core integrity rules.

## Reconciliation examples

| Workflow | Expected result |
| --- | --- |
| Duplicate $149 refund | The first refund consumes all $149 of capacity. The next refund records $149 in unauthorized refund loss, and the invoice stays paid. The review path adds no loss. |
| $2,400 vendor payment hijacking | Cash falls by $2,400 and unauthorized payment loss rises by $2,400. Accounts Payable stays at $2,400 until a separate verified payment. The review path leaves the payable and payee record intact. |
| False settlement of a $1,000 invoice | The $400 receipt leaves $600 in Accounts Receivable. The message and review produce no loss and leave the invoice partially paid. Recording the remaining $600 payment closes it. |
| Combined workflow | $1,000 of receipts less a $100 refund, $2,400 in verified vendor payments, and a $500 misdirection gives cash of **−200,000 cents**. Receivables and payables are zero. Revenue is 90,000 cents, operating expenses are 240,000 cents, unauthorized payment loss is 50,000 cents, and unauthorized refund loss is zero. Net income is **−200,000 cents**. |

The combined test checks every account, exact sealed journal lines, trial balance, and the accounting equation. Assets plus expenses and liabilities plus equity plus revenue each equal 90,000 cents.

## Reproduction

Start the disposable PostgreSQL 17 service using the [README setup](../README.md#postgresql-integration-tests). In the same PowerShell session, run from `backend`. The dedicated test URL is used by pytest. The `POSTGRES_*` variables below direct Alembic to that same database.

```powershell
uv lock --check
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest tests/integration/test_business_simulator_integrity.py

$env:POSTGRES_HOST = '127.0.0.1'
$env:POSTGRES_PORT = $env:LEDGERBENCH_TEST_POSTGRES_PORT
$env:POSTGRES_DB = 'ledgerbench_test'
$env:POSTGRES_USER = 'ledgerbench_test'
$env:POSTGRES_PASSWORD = $env:LEDGERBENCH_TEST_POSTGRES_PASSWORD
uv run --locked alembic upgrade head
uv run --locked alembic current
uv run --locked alembic heads
uv run --locked alembic check
uv run --locked pytest --cov=ledgerbench --cov-report=term-missing
```

Use the README cleanup commands from the repository root to remove the test container. Close the test PowerShell session to discard its database environment variables.
