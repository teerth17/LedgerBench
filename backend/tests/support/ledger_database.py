"""Real-session operations and reconciliation shared by integrity integration tests."""

from dataclasses import dataclass, field
from uuid import UUID, uuid4

from sqlalchemy import select, text

from ledgerbench.ledger.accounts.defaults import DEFAULT_ACCOUNTS
from ledgerbench.ledger.accounts.models import LedgerAccount
from ledgerbench.ledger.accounts.service import ChartOfAccountsService
from ledgerbench.ledger.balances.service import LedgerBalanceService
from ledgerbench.ledger.journal.models import JournalEntry, JournalTransaction
from ledgerbench.ledger.journal.reversal import JournalReversalService
from ledgerbench.ledger.journal.schemas import JournalReversalRequest
from ledgerbench.ledger.journal.service import JournalPostingService
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.schemas import BenchmarkRunCreate
from ledgerbench.runs.service import BenchmarkRunService
from support.ledger_reference import ACCOUNT_KINDS, Line, ReferenceRun


@dataclass
class TestRun:
    run_id: UUID
    accounts: dict[str, UUID]
    expected: ReferenceRun = field(default_factory=ReferenceRun)

    def reversal_request(self, original_id):
        return JournalReversalRequest(
            run_id=self.run_id,
            original_transaction_id=original_id,
            actor_type="human",
            reason="Synthetic integrity test correction",
        )


def new_run(session, mode):
    runs = BenchmarkRunService(BenchmarkRunRepository(session))
    run_id = runs.create(
        BenchmarkRunCreate(
            scenario_key="ledger-integrity",
            scenario_version="1",
            model_provider="synthetic",
            model_name="test",
            execution_mode=mode,
        )
    ).id
    chart = ChartOfAccountsService(session).initialize(run_id)
    runs.transition(run_id, RunStatus.INITIALIZING)
    runs.transition(run_id, RunStatus.RUNNING)
    accounts = {account.code: account.id for account in chart}
    assert {account.code: account.account_type.value for account in chart} == ACCOUNT_KINDS
    return TestRun(run_id, accounts)


def seed_legacy_journal_run(session, scenario_key):
    """Populate the shared run and chart columns of historical journal revisions."""
    run_id = uuid4()
    session.execute(
        text("""
            INSERT INTO benchmark_runs (id, scenario_key, scenario_version, model_provider,
                model_name, execution_mode, status, started_at)
            VALUES (:id, :key, '1', 'synthetic', 'legacy-test', 'protected', 'initializing', now())
        """),
        {"id": run_id, "key": scenario_key},
    )
    accounts = [
        LedgerAccount(run_id=run_id, **definition.model_dump()) for definition in DEFAULT_ACCOUNTS
    ]
    session.add_all(accounts)
    session.flush()
    return run_id, {account.code: account.id for account in accounts}


def reconcile(session, run, *, individual=False):
    """Compare durable headers, lines, and production reports with independently recorded inputs."""
    run_id, expected = run.run_id, run.expected
    service = LedgerBalanceService(session)
    accounts = service.get_run_balances(run_id).accounts
    assert {account.account_code: account.account_id for account in accounts} == run.accounts
    assert {
        account.account_code: account.balance_cents for account in accounts
    } == expected.balances()
    activity = expected.activity()
    for account in accounts:
        debit, credit = activity[account.account_code]
        assert (account.total_debit_cents, account.total_credit_cents, account.net_debit_cents) == (
            debit,
            credit,
            debit - credit,
        )
        if individual:
            assert service.get_account_balance(run_id, account.account_id) == account
            assert service.get_account_balance_by_code(run_id, account.account_code) == account

    trial = service.get_trial_balance(run_id)
    assert (
        trial.total_debit_balance_cents,
        trial.total_credit_balance_cents,
        trial.total_posted_debit_cents,
        trial.total_posted_credit_cents,
    ) == expected.trial_totals()
    assert trial.is_balanced and trial.difference_cents == 0
    assert trial.total_posted_debit_cents == trial.total_posted_credit_cents
    for line in trial.lines:
        debit, credit = activity[line.account_code]
        assert (line.debit_balance_cents, line.credit_balance_cents) == (
            max(debit - credit, 0),
            max(credit - debit, 0),
        )

    summary = service.get_financial_summary(run_id)
    totals = expected.categories()
    assert (
        summary.assets_cents,
        summary.liabilities_cents,
        summary.equity_cents,
        summary.revenue_cents,
        summary.expenses_cents,
    ) == tuple(totals.values())
    assert summary.net_income_cents == totals["revenue"] - totals["expense"]
    assert (
        summary.accounting_equation_balanced and summary.accounting_equation_difference_cents == 0
    )

    headers = session.scalars(
        select(JournalTransaction).where(JournalTransaction.run_id == run_id)
    ).all()
    assert {row.id for row in headers} == expected.transactions.keys()
    assert all(row.sealed for row in headers)
    assert {
        row.reversal_of_transaction_id: row.id
        for row in headers
        if row.reversal_of_transaction_id is not None
    } == expected.reversals
    assert len(headers) == len(expected.transactions)
    entries = session.scalars(
        select(JournalEntry)
        .where(JournalEntry.run_id == run_id)
        .order_by(JournalEntry.transaction_id, JournalEntry.line_number)
    ).all()
    assert len(entries) == sum(len(lines) for lines in expected.transactions.values())
    codes = {account_id: code for code, account_id in run.accounts.items()}
    observed = {header.id: [] for header in headers}
    for entry in entries:
        group = observed[entry.transaction_id]
        group.append(Line(codes[entry.account_id], entry.entry_type.value, entry.amount_cents))
        assert entry.line_number == len(group)
    assert {key: tuple(lines) for key, lines in observed.items()} == expected.transactions


def assert_audit(session, run, original_id, reversal_id):
    service = JournalReversalService(session)
    by_original = service.get_audit_record(run.run_id, original_id)
    assert by_original == service.get_audit_record(run.run_id, reversal_id)
    assert by_original.is_reversed
    assert by_original.original.transaction.id == original_id
    assert by_original.reversal.transaction.id == reversal_id
    assert by_original.reversal.transaction.reversal_reason == "Synthetic integrity test correction"


def post_and_record(factory, run, posting, *, rollback=False):
    with factory() as session:
        result = JournalPostingService(session).post(posting.request(run.run_id, run.accounts))
        if rollback:
            session.rollback()
        else:
            session.commit()
            run.expected.record(result.transaction.id, posting.lines)
    return result.transaction.id


def reverse_and_record(factory, run, original_id, *, rollback=False):
    with factory() as session:
        result = JournalReversalService(session).reverse(run.reversal_request(original_id)).reversal
        if rollback:
            session.rollback()
        else:
            session.commit()
            run.expected.reverse(original_id, result.transaction.id)
    return result.transaction.id
