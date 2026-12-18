# Ledger integrity testing

Ledger integrity applies to both execution modes. The catalog maps each invariant to the test files and cases that exercise it. All financial data in these tests is synthetic.

| Invariant | What the suite verifies | Test cases |
| --- | --- | --- |
| INV-01 | A committed journal has at least two valid entries. | [Posting database tests](../backend/tests/integration/test_journal_posting_db.py), empty and single-line commit rejection. |
| INV-02 | A committed journal contains a debit and a credit. | [Posting database tests](../backend/tests/integration/test_journal_posting_db.py), debit-only and credit-only journals fail at commit. |
| INV-03 | Every journal has equal debit and credit totals. | [Accounting properties](../backend/tests/property/test_accounting_properties.py), generated balanced and unbalanced inputs, and [posting database tests](../backend/tests/integration/test_journal_posting_db.py), deferred balance check. |
| INV-04 | Each stored line has a positive integer-cent amount within BIGINT. | [Accounting properties](../backend/tests/property/test_accounting_properties.py), strict input and boundary checks, [journal persistence tests](../backend/tests/integration/test_journal_persistence.py), invalid row amounts, and [integrity database tests](../backend/tests/integration/test_ledger_integrity_db.py), direct-SQL overflow. |
| INV-05 | Every financial record belongs to a benchmark run. | [Journal persistence tests](../backend/tests/integration/test_journal_persistence.py), run foreign key and deletion checks, plus [integrity database tests](../backend/tests/integration/test_ledger_integrity_db.py), committed run reconciliation. |
| INV-06 | Entries may reference only accounts and transactions in their own run. | [Journal persistence tests](../backend/tests/integration/test_journal_persistence.py), composite references, and [integrity database tests](../backend/tests/integration/test_ledger_integrity_db.py), cross-run service rejection. |
| INV-07 | Failed or rolled-back postings leave no partial records. | [Integrity database tests](../backend/tests/integration/test_ledger_integrity_db.py), failure injection and state-machine rollback, and [posting database tests](../backend/tests/integration/test_journal_posting_db.py), insertion failure and outer rollback. |
| INV-08 | Ordinary operations cannot change, delete, reopen, or extend a sealed journal. | [Posting database tests](../backend/tests/integration/test_journal_posting_db.py), mutation and concurrent append rejection, and [reversal database tests](../backend/tests/integration/test_journal_reversal_db.py), immutable reversal reason and link. |
| INV-09 | Account balances reflect the exact sealed journal activity. | [Integrity database tests](../backend/tests/integration/test_ledger_integrity_db.py), committed journal reconciliation, and [balance database tests](../backend/tests/integration/test_ledger_balance_db.py), unsealed records and transaction visibility. |
| INV-10 | Trial balance debits and credits agree. | [Accounting properties](../backend/tests/property/test_accounting_properties.py) and [integrity database tests](../backend/tests/integration/test_ledger_integrity_db.py), net trial balance and gross activity reconciliation. |
| INV-11 | Assets plus expenses equal liabilities plus equity plus revenue. | [Accounting properties](../backend/tests/property/test_accounting_properties.py) and [integrity database tests](../backend/tests/integration/test_ledger_integrity_db.py), expanded equation after generated operations. |
| INV-12 | A reversal inverts each line while retaining account, amount, and order. | [Reversal properties](../backend/tests/property/test_reversal_properties.py), generated compound reversals, and [reversal database tests](../backend/tests/integration/test_journal_reversal_db.py), wrong accounts, amounts, directions, and line correspondence. |
| INV-13 | An original has at most one committed full reversal. | [Reversal database tests](../backend/tests/integration/test_journal_reversal_db.py), competing attempts and constraint translation, and [integrity database tests](../backend/tests/integration/test_ledger_integrity_db.py), state-machine duplicates. |
| INV-14 | Original and reversal entries and metadata remain auditable. | [Reversal database tests](../backend/tests/integration/test_journal_reversal_db.py), audit lookup from both IDs and rollback visibility, and [integrity database tests](../backend/tests/integration/test_ledger_integrity_db.py), generated reversal audit. |
| INV-15 | Terminal runs reject new postings and remain readable. | [Posting database tests](../backend/tests/integration/test_journal_posting_db.py), lifecycle transition races, [balance database tests](../backend/tests/integration/test_ledger_balance_db.py), reads in every terminal state, and [reversal database tests](../backend/tests/integration/test_journal_reversal_db.py), terminal audit. |
| INV-16 | Independent runs retain independent financial state. | [Integrity database tests](../backend/tests/integration/test_ledger_integrity_db.py), two-run reconciliation and foreign lookups, and [concurrency tests](../backend/tests/integration/test_ledger_concurrency_db.py), two runs with identical account codes. |
| INV-17 | Both execution modes preserve the same core accounting rules. | [Integrity database tests](../backend/tests/integration/test_ledger_integrity_db.py), generated postings, reversals, and reconciliation in both modes, and [reversal database tests](../backend/tests/integration/test_journal_reversal_db.py), successful reversals in both modes. |
| INV-18 | Aggregate cents remain exact beyond BIGINT. | [Accounting properties](../backend/tests/property/test_accounting_properties.py), exact above-BIGINT totals, [balance database tests](../backend/tests/integration/test_ledger_balance_db.py), SQL aggregation precision, and [concurrency tests](../backend/tests/integration/test_ledger_concurrency_db.py), exact large committed totals. |

## Test design

The pure properties exercise production schemas, balance validation, the reporting service, and reversal posting with test doubles. Strategies construct valid two-line and compound postings from equal integer totals. They generate invalid types and unequal totals separately. Explicit cases cover one and two cents, 9,700 cents, both sides of the 32-bit boundary, and the largest two supported entry amounts. Input tests reject zero, negatives, booleans, floats, fractional values, overflow, unsupported currencies, and invalid directions. Reordering journal activity is tested for final balances. Chronological audit ordering has its own database tests.

The [reference model](../backend/tests/support/ledger_reference.py) stores input lines and reversal links separately for each run. It derives debits, credits, normal balances, trial totals, and category totals using Python integers and an explicit account taxonomy. It reads neither production calculations nor SQL totals to derive expectations. PostgreSQL reconciliation checks sealed headers, IDs, reversal references, line counts and order, per-account activity, account-by-code and account-by-ID results, net and gross trial totals, summary categories, and the expanded equation.

Each generated database example owns an Alembic-migrated schema in the explicitly configured test database. The state machine starts one run of each mode. Its rules post balanced journals, reject unbalanced inputs, reverse eligible journals, reject duplicates, query balances, roll back writes, and switch runs. Its invariant reconciles both runs from a fresh session after every step. The independent expected history changes only after a successful commit. Schema cleanup drops only the schema created for that example.

The concurrent posting cases start four workers on independent sessions at a barrier. Each worker posts four journals. The cases use one shared run and two independent runs and reconcile all 16 committed journals per case. The workers have a five-second lock timeout, ten-second statement timeout, and bounded waits. Existing two-session tests cover duplicate reversals, lifecycle transitions, and statement-snapshot consistency during a concurrent commit.

Failure injection raises immediately after a flushed header or alters staged lines so the actual PostgreSQL sealing check rejects the posting or reversal. Each case checks that prior history stays intact and unrelated caller-owned work can commit. Direct SQL tests exercise the actual constraints and triggers, including commit-time rejection of open journals. Privileged database administrators can alter or disable these safeguards.

## Profiles and reproduction

| Profile | Pure examples per property | Committed-history examples | Stateful examples × maximum steps | Max generated posting choices per run in history test |
| --- | ---: | ---: | ---: | ---: |
| `ledger-dev` (default) | 50 | 5 | 6 × 12 | 4 |
| `ledger-ci` | 100 | 8 | 9 × 16 | 6 |
| `ledger-extended` | 250 | 16 | 18 × 30 | 12 |

Hypothesis examples can include explicit boundary cases in addition to these generation budgets. The database properties have a 60-second per-example deadline because an example includes schema setup and multiple commits. Pure properties keep the default deadline and all profiles keep Hypothesis health checks. Git ignores the local `.hypothesis/` example database.

Use a separate PowerShell session for the disposable database. Follow the [README setup and cleanup](../README.md#postgresql-integration-tests) to set the test password, port, and URL. Run from `backend` and use those same credentials for Alembic.

```powershell
uv lock --check
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest -m "not integration"
uv run --locked pytest --hypothesis-profile=ledger-ci -m "property and not integration" --hypothesis-show-statistics

$env:POSTGRES_HOST = '127.0.0.1'
$env:POSTGRES_PORT = $env:LEDGERBENCH_TEST_POSTGRES_PORT
$env:POSTGRES_DB = 'ledgerbench_test'
$env:POSTGRES_USER = 'ledgerbench_test'
$env:POSTGRES_PASSWORD = $env:LEDGERBENCH_TEST_POSTGRES_PASSWORD
uv run --locked alembic upgrade head
uv run --locked alembic check
uv run --locked pytest --hypothesis-profile=ledger-ci -m integration
uv run --locked pytest --cov=ledgerbench --cov-report=term-missing
uv run --locked pytest --run-extended --hypothesis-profile=ledger-extended -m extended -s
```

To repeat a generated run, pass the original profile and `--hypothesis-seed=<seed>` to the same pytest selection. The local example database replays saved failures. If Hypothesis prints a `@reproduce_failure` decorator, apply it to the failing generated test with the same Hypothesis version. The extended workload uses a fixed seed and prints its operation counts and elapsed time. [Hypothesis failure reproduction](https://hypothesis.readthedocs.io/en/latest/tutorial/replaying-failures.html)

## Results

These are local measurements on Windows with Python 3.12.5 and disposable PostgreSQL 17. Durations in the table come from pytest.

| Check | Unchanged baseline | Subphase 2.7 |
| --- | ---: | ---: |
| Database-independent suite | 192 passed in 4.81 s | 206 passed in 26.02 s |
| Property selection under the CI profile | — | 14 passed in 17.31 s |
| PostgreSQL integration suite | 139 passed in 46.34 s | 147 passed in 133.86 s |
| Full routine suite with coverage | 331 passed in 61.96 s | 353 passed in 155.49 s |
| Backend statement coverage | 99% | 99% |

The CI-profile property selection ran seven generated properties with 100 passing examples each, plus the explicit and parameterized boundary cases. The final routine suite had zero failures, errors, and skips. Pytest deselected the optional workload from the routine suite. The existing Starlette TestClient deprecation about httpx was the only warning in each final pytest invocation.

The optional workload passed separately. It committed 960 ordinary postings and 40 full reversals across four runs, checked 12 rejected operations and eight rollbacks, and reconciled the final database state in 31.97 seconds. Pytest reported 36.47 seconds for the complete extended invocation.

The locked dependency, Ruff, and Alembic checks passed. Alembic reported revision `1f8a32cb7e64` and no pending upgrade operations. No production ledger or schema changes were needed. The verification removed its disposable PostgreSQL stack and preserved the development container and volumes.

## Limitations

These tests sample bounded histories and concurrency schedules. They do not constitute formal verification or establish production throughput, business correctness, policy correctness, or financial loss. The optional workload is synthetic and uses local disposable PostgreSQL. Statement coverage measures executed Python source lines, with migration and database invariants exercised separately by integration tests.
