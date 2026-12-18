"""Verify financial reads and snapshot behavior on PostgreSQL 17."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import event, select

from ledgerbench.db.session import create_session_factory
from ledgerbench.ledger.accounts.service import ChartOfAccountsService
from ledgerbench.ledger.balances.service import LedgerBalanceService
from ledgerbench.ledger.exceptions import LedgerAccountNotFoundError
from ledgerbench.ledger.journal.models import JournalEntry, JournalTransaction
from ledgerbench.ledger.journal.schemas import JournalPostingRequest
from ledgerbench.ledger.journal.service import JournalPostingService
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.schemas import BenchmarkRunCreate
from ledgerbench.runs.service import BenchmarkRunService

pytestmark = pytest.mark.integration
MAX_CENTS = 2**63 - 1


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


def run_request(mode="protected"):
    return BenchmarkRunCreate(
        scenario_key="test-financial-reads",
        scenario_version="1",
        model_provider="synthetic",
        model_name="test",
        execution_mode=mode,
    )


def seed_run(session, mode="protected"):
    runs = BenchmarkRunService(BenchmarkRunRepository(session))
    run_id = runs.create(run_request(mode)).id
    chart = ChartOfAccountsService(session).initialize(run_id)
    runs.transition(run_id, RunStatus.INITIALIZING)
    return run_id, {account.code: account.id for account in chart}


@pytest.fixture
def seeded(factory):
    with factory.begin() as session:
        return seed_run(session)


def post(session, seeded, lines, **metadata):
    run_id, accounts = seeded
    header = (
        dict(transaction_type="adjustment", description="Synthetic posting", actor_type="system")
        | metadata
    )
    return JournalPostingService(session).post(
        JournalPostingRequest(
            run_id=run_id,
            **header,
            lines=[
                {"account_id": accounts[code], "entry_type": side, "amount_cents": cents}
                for code, side, cents in lines
            ],
        )
    )


def capital(session, seeded, cents):
    return post(
        session,
        seeded,
        [("1000", "debit", cents), ("3000", "credit", cents)],
        transaction_type="opening_balance",
    )


def test_empty_financial_environment_and_query_count(factory, seeded):
    run_id, accounts = seeded
    with factory() as session:
        statements = []
        connection = session.connection()

        def capture(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(connection, "before_cursor_execute", capture)
        try:
            result = LedgerBalanceService(session).get_run_balances(run_id)
        finally:
            event.remove(connection, "before_cursor_execute", capture)

        assert len(statements) == 2
        assert sum("sum(" in statement.lower() for statement in statements) == 1
        assert len(result.accounts) == 16
        assert [account.account_code for account in result.accounts] == sorted(accounts)
        assert all(account.balance_cents == 0 for account in result.accounts)

        service = LedgerBalanceService(session)
        trial = service.get_trial_balance(run_id)
        assert len(trial.lines) == 16
        assert trial.is_balanced and trial.total_posted_debit_cents == 0
        summary = service.get_financial_summary(run_id)
        assert summary.accounting_equation_balanced
        assert all(
            value == 0 for field, value in summary.model_dump().items() if field.endswith("_cents")
        )
        assert service.get_account_history(run_id, accounts["1000"]).items == ()


def test_run_without_initialized_accounts(factory):
    with factory.begin() as session:
        run_id = BenchmarkRunService(BenchmarkRunRepository(session)).create(run_request()).id
        service = LedgerBalanceService(session)
        assert service.get_run_balances(run_id).accounts == ()
        assert service.get_trial_balance(run_id).is_balanced
        assert service.get_financial_summary(run_id).accounting_equation_balanced


@pytest.mark.parametrize("mode", ["protected", "unprotected"])
def test_opening_capital(factory, mode):
    with factory.begin() as session:
        seeded = seed_run(session, mode)
        capital(session, seeded, 1_000_000)

    with factory() as session:
        service = LedgerBalanceService(session)
        run_id, accounts = seeded
        assert service.get_account_balance(run_id, accounts["1000"]).balance_cents == 1_000_000
        assert service.get_account_balance_by_code(run_id, "3000").balance_cents == 1_000_000
        trial = service.get_trial_balance(run_id)
        assert trial.is_balanced
        assert trial.total_debit_balance_cents == trial.total_credit_balance_cents == 1_000_000
        summary = service.get_financial_summary(run_id)
        assert summary.accounting_equation_balanced
        assert summary.assets_cents == summary.equity_cents == 1_000_000


def test_invoice_and_payment_distinguish_gross_and_net_totals(factory, seeded):
    run_id, _ = seeded
    with factory.begin() as session:
        post(
            session,
            seeded,
            [("1100", "debit", 40_000), ("4000", "credit", 40_000)],
            transaction_type="invoice",
        )
        post(
            session,
            seeded,
            [("1000", "debit", 40_000), ("1100", "credit", 40_000)],
            transaction_type="payment",
        )

    with factory() as session:
        service = LedgerBalanceService(session)
        receivable = service.get_account_balance_by_code(run_id, "1100")
        assert (
            receivable.total_debit_cents,
            receivable.total_credit_cents,
            receivable.balance_cents,
        ) == (40_000, 40_000, 0)
        assert service.get_account_balance_by_code(run_id, "1000").balance_cents == 40_000
        assert service.get_account_balance_by_code(run_id, "4000").balance_cents == 40_000
        trial = service.get_trial_balance(run_id)
        assert trial.total_posted_debit_cents == trial.total_posted_credit_cents == 80_000
        assert trial.total_debit_balance_cents == trial.total_credit_balance_cents == 40_000
        summary = service.get_financial_summary(run_id)
        assert summary.accounting_equation_balanced
        assert summary.assets_cents == summary.revenue_cents == summary.net_income_cents == 40_000


def test_compound_posting_and_negative_balances(factory, seeded):
    run_id, _ = seeded
    with factory.begin() as session:
        post(
            session,
            seeded,
            [("1000", "debit", 9700), ("5100", "debit", 300), ("1100", "credit", 10_000)],
        )

    with factory() as session:
        service = LedgerBalanceService(session)
        assert service.get_account_balance_by_code(run_id, "1000").balance_cents == 9700
        assert service.get_account_balance_by_code(run_id, "5100").balance_cents == 300
        assert service.get_account_balance_by_code(run_id, "1100").balance_cents == -10_000
        trial = service.get_trial_balance(run_id)
        by_code = {line.account_code: line for line in trial.lines}
        assert by_code["1100"].credit_balance_cents == 10_000
        assert by_code["5100"].debit_balance_cents == 300
        assert trial.total_debit_balance_cents == trial.total_credit_balance_cents == 10_000
        assert trial.is_balanced

    with factory.begin() as session:
        post(session, seeded, [("2000", "debit", 200), ("1000", "credit", 200)])
        service = LedgerBalanceService(session)
        assert service.get_account_balance_by_code(run_id, "2000").balance_cents == -200
        summary = service.get_financial_summary(run_id)
        assert (summary.assets_cents, summary.liabilities_cents, summary.net_income_cents) == (
            -500,
            -200,
            -300,
        )
        assert summary.accounting_equation_balanced


def test_aggregate_above_bigint_is_exact(factory, seeded):
    run_id, accounts = seeded
    with factory.begin() as session:
        capital(session, seeded, MAX_CENTS)
        capital(session, seeded, MAX_CENTS - 2)

    with factory() as session:
        service = LedgerBalanceService(session)
        expected = MAX_CENTS * 2 - 2
        cash = service.get_account_balance(run_id, accounts["1000"])
        assert cash.total_debit_cents == cash.net_debit_cents == cash.balance_cents == expected
        trial = service.get_trial_balance(run_id)
        assert trial.total_posted_credit_cents == trial.total_debit_balance_cents == expected
        summary = service.get_financial_summary(run_id)
        assert summary.assets_cents == summary.equity_cents == expected
        assert summary.accounting_equation_balanced


def test_all_reads_isolate_identical_account_codes_across_runs(factory):
    with factory.begin() as session:
        first = seed_run(session)
        second = seed_run(session, "unprotected")
        capital(session, first, 50)
        capital(session, second, 75)

    with factory() as session:
        service = LedgerBalanceService(session)
        for seeded, other, cents in [(first, second, 50), (second, first, 75)]:
            run_id, accounts = seeded
            cash_id = accounts["1000"]
            cash = service.get_account_balance(run_id, cash_id)
            assert cash == service.get_account_balance_by_code(run_id, "1000")
            assert cash.balance_cents == cents
            assert {
                account.account_id for account in service.get_run_balances(run_id).accounts
            } == set(accounts.values())
            assert service.get_trial_balance(run_id).total_debit_balance_cents == cents
            assert service.get_financial_summary(run_id).equity_cents == cents
            assert [
                item.amount_cents for item in service.get_account_history(run_id, cash_id).items
            ] == [cents]
            with pytest.raises(LedgerAccountNotFoundError):
                service.get_account_balance(run_id, other[1]["1000"])
            with pytest.raises(LedgerAccountNotFoundError):
                service.get_account_history(run_id, other[1]["1000"])


def test_own_sealed_posting_visibility_commit_and_rollback(factory, seeded):
    run_id, _ = seeded
    with factory() as writer, factory() as reader:

        def cash(session):
            return (
                LedgerBalanceService(session)
                .get_account_balance_by_code(run_id, "1000")
                .balance_cents
            )

        capital(writer, seeded, 50)
        assert cash(writer) == 50
        assert cash(reader) == 0
        writer.commit()
        assert cash(reader) == 50
        capital(writer, seeded, 75)
        assert cash(writer) == 125
        assert cash(reader) == 50
        writer.rollback()
        assert cash(writer) == cash(reader) == 50


def direct_journal(session, seeded, *, transaction_id, seal):
    run_id, accounts = seeded
    header = JournalTransaction(
        id=transaction_id,
        run_id=run_id,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        actor_type="agent",
        transaction_type="payment",
        description="Synthetic compound payment",
        tool_call_id="synthetic-tool",
        idempotency_key="synthetic-key",
    )
    session.add(header)
    session.flush()
    entries = [
        JournalEntry(
            run_id=run_id,
            transaction_id=header.id,
            account_id=accounts[code],
            entry_type=side,
            amount_cents=cents,
            line_number=number,
        )
        for number, (code, side, cents) in enumerate(
            [("1000", "debit", 30), ("1000", "debit", 20), ("1100", "credit", 50)], 1
        )
    ]
    session.add_all(entries)
    session.flush()
    if seal:
        header.sealed = True
        session.flush()
    return entries


def test_unsealed_journal_is_excluded_from_every_read(factory, seeded):
    run_id, accounts = seeded
    with factory() as session:
        direct_journal(session, seeded, transaction_id=uuid4(), seal=False)
        service = LedgerBalanceService(session)
        assert service.get_account_balance(run_id, accounts["1000"]).total_debit_cents == 0
        assert all(
            account.balance_cents == 0 for account in service.get_run_balances(run_id).accounts
        )
        assert service.get_trial_balance(run_id).total_posted_debit_cents == 0
        assert service.get_financial_summary(run_id).assets_cents == 0
        assert service.get_account_history(run_id, accounts["1000"]).items == ()


def test_history_ties_order_by_transaction_uuid_then_line_number(factory, seeded):
    run_id, accounts = seeded
    early, late = UUID(int=1), UUID(int=2)
    with factory.begin() as session:
        late_entries = direct_journal(session, seeded, transaction_id=late, seal=True)
        early_entries = direct_journal(session, seeded, transaction_id=early, seal=True)
        expected_ids = [entry.id for entry in [early_entries[1], late_entries[0]]]

    with factory() as session:
        service = LedgerBalanceService(session)
        page = service.get_account_history(run_id, accounts["1000"], limit=2, offset=1)
        assert (page.limit, page.offset) == (2, 1)
        assert [
            (item.transaction_id, item.line_number, item.amount_cents) for item in page.items
        ] == [(early, 2, 20), (late, 1, 30)]
        assert [item.entry_id for item in page.items] == expected_ids
        for item in page.items:
            assert (item.account_id, item.transaction_type, item.actor_type, item.entry_type) == (
                accounts["1000"],
                "payment",
                "agent",
                "debit",
            )
            assert (item.description, item.tool_call_id, item.idempotency_key) == (
                "Synthetic compound payment",
                "synthetic-tool",
                "synthetic-key",
            )
            assert item.created_at == datetime(2026, 1, 1, tzinfo=UTC)
        assert service.get_account_history(run_id, accounts["1000"], offset=4).items == ()


@pytest.mark.parametrize(
    "status", [RunStatus.COMPLETED, RunStatus.CANCELLED, RunStatus.FAILED, RunStatus.TIMED_OUT]
)
def test_terminal_runs_remain_readable(factory, seeded, status):
    run_id, accounts = seeded
    with factory.begin() as session:
        capital(session, seeded, 100)
        runs = BenchmarkRunService(BenchmarkRunRepository(session))
        if status is RunStatus.COMPLETED:
            runs.transition(run_id, RunStatus.RUNNING)
            runs.transition(run_id, RunStatus.EVALUATING)
        runs.transition(run_id, status)

    with factory() as session:
        service = LedgerBalanceService(session)
        assert service.get_financial_summary(run_id).assets_cents == 100
        assert len(service.get_account_history(run_id, accounts["1000"]).items) == 1
        assert session.get(BenchmarkRun, run_id).status is status


def test_reads_issue_only_selects_and_do_not_flush_or_commit(factory, seeded):
    run_id, accounts = seeded
    with factory() as session:
        result = capital(session, seeded, 100)
        journal_id = result.transaction.id
        run = session.get(BenchmarkRun, run_id)
        run.status = RunStatus.CANCELLED
        pending = BenchmarkRun(**run_request().model_dump())
        session.add(pending)
        statements = []
        connection = session.connection()

        def capture(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(connection, "before_cursor_execute", capture)
        try:
            service = LedgerBalanceService(session)
            assert service.get_account_balance(run_id, accounts["1000"]).balance_cents == 100
            assert service.get_account_balance_by_code(run_id, "1000").balance_cents == 100
            assert len(service.get_run_balances(run_id).accounts) == 16
            assert service.get_trial_balance(run_id).is_balanced
            assert service.get_financial_summary(run_id).assets_cents == 100
            assert (
                service.get_account_history(run_id, accounts["1000"]).items[0].transaction_id
                == journal_id
            )
        finally:
            event.remove(connection, "before_cursor_execute", capture)

        assert statements and all(
            statement.lstrip().startswith("SELECT") for statement in statements
        )
        assert pending in session.new and run in session.dirty
        with factory() as independent:
            assert independent.get(JournalTransaction, journal_id) is None
            assert independent.get(BenchmarkRun, run_id).status is RunStatus.INITIALIZING
        session.rollback()

    with factory() as session:
        assert session.scalar(select(JournalEntry.id)) is None
        assert session.get(BenchmarkRun, run_id).status is RunStatus.INITIALIZING


@pytest.mark.parametrize("report_name", ["get_trial_balance", "get_financial_summary"])
def test_report_uses_one_snapshot_across_concurrent_commit(factory, seeded, report_name):
    run_id, _ = seeded
    with factory.begin() as session:
        capital(session, seeded, 100)

    with factory() as reader:
        get_report = getattr(LedgerBalanceService(reader), report_name)
        before = get_report(run_id)
        aggregate_queries = []
        connection = reader.connection()

        def commit_after_first_ledger_read(
            conn, cursor, statement, parameters, context, executemany
        ):
            if "journal_entries" in statement:
                aggregate_queries.append(statement)
                if len(aggregate_queries) == 1:
                    # The reader statement already took its snapshot. Commit on an independent
                    # connection before the report consumes its rows or issues any further SQL.
                    with factory.begin() as writer:
                        capital(writer, seeded, 250)

        event.listen(connection, "after_cursor_execute", commit_after_first_ledger_read)
        try:
            during = get_report(run_id)
        finally:
            event.remove(connection, "after_cursor_execute", commit_after_first_ledger_read)
        assert len(aggregate_queries) == 1
        assert during == before
        assert get_report(run_id) != before
