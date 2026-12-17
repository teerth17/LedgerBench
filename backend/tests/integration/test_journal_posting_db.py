"""Commit-boundary, isolation, and mutation checks on disposable PostgreSQL schemas."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4

import pytest
from alembic import command
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateSchema, DropSchema

from ledgerbench.db.session import create_session_factory
from ledgerbench.ledger.accounts.service import ChartOfAccountsService
from ledgerbench.ledger.exceptions import (
    InvalidJournalAccountError,
    InvalidJournalPostingError,
    InvalidRunPostingStatusError,
    UnbalancedJournalTransactionError,
)
from ledgerbench.ledger.journal.models import JournalTransaction
from ledgerbench.ledger.journal.repository import JournalRepository
from ledgerbench.ledger.journal.schemas import JournalPostingRequest
from ledgerbench.ledger.journal.service import JournalPostingService
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.schemas import BenchmarkRunCreate
from ledgerbench.runs.service import BenchmarkRunService

pytestmark = pytest.mark.integration
PREVIOUS = "5fa1a4c9e8bd"
MAX_CENTS = 2**63 - 1


@pytest.fixture
def isolated_journal_engine(engine, alembic_config, monkeypatch):
    schema = f"posting_test_{uuid4().hex}"
    with engine.begin() as connection:
        connection.execute(CreateSchema(schema))
    scoped = create_engine(
        engine.url,
        connect_args={"options": f"-csearch_path={schema} -cstatement_timeout=10000"},
        hide_parameters=True,
    )
    monkeypatch.setenv("PGOPTIONS", f"-csearch_path={schema}")
    try:
        yield scoped
    finally:
        scoped.dispose()
        with engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


def seed_run(session, mode="protected", status=RunStatus.INITIALIZING):
    service = BenchmarkRunService(BenchmarkRunRepository(session))
    run = service.create(
        BenchmarkRunCreate(
            scenario_key="test-posting",
            scenario_version="1",
            model_provider="synthetic",
            model_name="test",
            execution_mode=mode,
        )
    )
    chart = ChartOfAccountsService(session).initialize(run.id)
    service.transition(run.id, RunStatus.INITIALIZING)
    if status is RunStatus.RUNNING:
        service.transition(run.id, RunStatus.RUNNING)
    return run.id, {account.code: account.id for account in chart}


@pytest.fixture
def seeded(factory):
    with factory.begin() as session:
        return seed_run(session)


def request_for(run_id, accounts, lines, **metadata):
    header = (
        dict(
            run_id=run_id,
            transaction_type="adjustment",
            description="Synthetic posting",
            actor_type="system",
        )
        | metadata
    )
    return JournalPostingRequest(
        **header,
        lines=[
            {"account_id": accounts[code], "entry_type": side, "amount_cents": cents}
            for code, side, cents in lines
        ],
    )


def simple(run_id, accounts, **metadata):
    return request_for(
        run_id, accounts, [("1000", "debit", 100), ("1100", "credit", 100)], **metadata
    )


def direct_header(session, run_id):
    # A raw insert supports both the structural and posting migration revisions.
    transaction_id = uuid4()
    session.execute(
        text(
            "INSERT INTO journal_transactions (id, run_id, transaction_type, description, actor_type) "
            "VALUES (:id, :run_id, 'adjustment', 'Synthetic direct journal', 'system')"
        ),
        {"id": transaction_id, "run_id": run_id},
    )
    return transaction_id


def direct_line(session, run_id, transaction_id, account_id, side, cents, number):
    return session.execute(
        text(
            "INSERT INTO journal_entries "
            "(id, run_id, transaction_id, account_id, entry_type, amount_cents, line_number) "
            "VALUES (:id, :run, :journal, :account, :side, :cents, :number)"
        ),
        dict(
            id=uuid4(),
            run=run_id,
            journal=transaction_id,
            account=account_id,
            side=side,
            cents=cents,
            number=number,
        ),
    )


def assert_empty_journal(session):
    assert session.scalar(text("SELECT count(*) FROM journal_transactions")) == 0
    assert session.scalar(text("SELECT count(*) FROM journal_entries")) == 0


def test_simple_posting_commits_and_preserves_duplicate_audit_metadata(factory, seeded):
    run_id, accounts = seeded
    with factory.begin() as session:
        service = JournalPostingService(session)
        request = simple(
            run_id,
            accounts,
            transaction_type="opening_balance",
            idempotency_key="same",
            tool_call_id="call-42",
        )
        first, second = service.post(request), service.post(request)

    with factory() as session:
        journals = JournalRepository(session)
        assert first.transaction.id != second.transaction.id
        for result in (first, second):
            header = journals.get_transaction(run_id, result.transaction.id)
            assert (
                header.sealed
                and header.idempotency_key == "same"
                and header.tool_call_id == "call-42"
            )
            entries = journals.list_entries(run_id, header.id)
            assert [
                (entry.line_number, entry.entry_type, entry.amount_cents) for entry in entries
            ] == [
                (1, "debit", 100),
                (2, "credit", 100),
            ]


def test_compound_posting_and_run_scoped_reads(factory, seeded):
    run_id, accounts = seeded
    with factory.begin() as session:
        other_id, other_accounts = seed_run(session, "unprotected", RunStatus.RUNNING)
        service = JournalPostingService(session)
        compound = service.post(
            request_for(
                run_id,
                accounts,
                [
                    ("1000", "debit", 9700),
                    ("5100", "debit", 300),
                    ("1100", "credit", 10000),
                ],
            )
        )
        other = service.post(simple(other_id, other_accounts))

    with factory() as session:
        journals = JournalRepository(session)
        journal_id = compound.transaction.id
        assert [entry.amount_cents for entry in journals.list_entries(run_id, journal_id)] == [
            9700,
            300,
            10000,
        ]
        assert journals.get_transaction(other_id, other.transaction.id).sealed
        assert journals.get_transaction(other_id, journal_id) is None
        assert journals.list_entries(other_id, journal_id) == []


def test_aggregate_totals_can_exceed_bigint(factory, seeded):
    run_id, accounts = seeded
    with factory.begin() as session:
        result = JournalPostingService(session).post(
            request_for(
                run_id,
                accounts,
                [
                    ("1000", "debit", MAX_CENTS),
                    ("1000", "debit", MAX_CENTS),
                    ("1100", "credit", MAX_CENTS),
                    ("1100", "credit", MAX_CENTS),
                ],
            )
        )
    assert result.transaction.sealed


def test_invalid_postings_leave_no_rows(factory, seeded):
    run_id, accounts = seeded
    with factory.begin() as session:
        _, other = seed_run(session)
        service = JournalPostingService(session)
        with pytest.raises(UnbalancedJournalTransactionError):
            service.post(
                request_for(run_id, accounts, [("1000", "debit", 40000), ("1100", "credit", 35000)])
            )
        with pytest.raises(InvalidJournalAccountError):
            service.post(simple(run_id, accounts | {"1100": other["1100"]}))
        assert_empty_journal(session)


def test_outer_rollback_removes_sealed_posting(factory, seeded):
    run_id, accounts = seeded
    with factory() as session:
        result = JournalPostingService(session).post(simple(run_id, accounts))
        assert result.transaction.sealed
        session.rollback()
    with factory() as session:
        assert_empty_journal(session)


def test_insertion_failure_rolls_back_posting_savepoint_only(factory, seeded, monkeypatch):
    run_id, accounts = seeded
    add_entries = JournalRepository.add_entries

    def duplicate_line_number(repo, entries):
        entries[-1].line_number = entries[0].line_number
        add_entries(repo, entries)

    monkeypatch.setattr(JournalRepository, "add_entries", duplicate_line_number)
    with factory.begin() as session:
        unrelated_run, _ = seed_run(session)
        with pytest.raises(
            InvalidJournalPostingError, match="^Database rejected the journal posting$"
        ):
            JournalPostingService(session).post(simple(run_id, accounts))
        assert_empty_journal(session)
    with factory() as session:
        assert session.get(BenchmarkRun, unrelated_run) is not None
        assert_empty_journal(session)


@pytest.mark.parametrize(
    ("lines", "constraint"),
    [
        ((), "journal_transaction_balanced"),
        ((("debit", 100),), "journal_transaction_balanced"),
        ((("debit", 100), ("debit", 100)), "journal_transaction_balanced"),
        ((("credit", 100), ("credit", 100)), "journal_transaction_balanced"),
        ((("debit", 40_000), ("credit", 35_000)), "journal_transaction_balanced"),
        ((("debit", 100), ("credit", 100)), "journal_transaction_sealed"),
    ],
)
def test_direct_invalid_or_unsealed_journals_fail_at_commit(factory, seeded, lines, constraint):
    run_id, accounts = seeded
    with factory() as session:
        journal_id = direct_header(session, run_id)
        for number, (side, cents) in enumerate(lines, 1):
            direct_line(session, run_id, journal_id, accounts["1000"], side, cents, number)
        with pytest.raises(IntegrityError) as error:
            session.commit()
        assert error.value.orig.diag.constraint_name == constraint
        session.rollback()
    with factory() as session:
        assert_empty_journal(session)


def test_valid_direct_sql_can_seal_and_commit(factory, seeded):
    run_id, accounts = seeded
    with factory.begin() as session:
        journal_id = direct_header(session, run_id)
        direct_line(session, run_id, journal_id, accounts["1000"], "debit", 100, 1)
        direct_line(session, run_id, journal_id, accounts["1100"], "credit", 100, 2)
        session.execute(
            text("UPDATE journal_transactions SET sealed = true WHERE id = :id"), {"id": journal_id}
        )
    with factory() as session:
        assert session.get(JournalTransaction, journal_id).sealed


def test_cannot_seal_an_unbalanced_header(factory, seeded):
    run_id, _ = seeded
    with factory() as session:
        journal_id = direct_header(session, run_id)
        with pytest.raises(IntegrityError) as error:
            session.execute(
                text("UPDATE journal_transactions SET sealed = true WHERE id = :id"),
                {"id": journal_id},
            )
        assert error.value.orig.diag.constraint_name == "journal_transaction_balanced"
        session.rollback()


@pytest.mark.parametrize(
    ("sql", "constraint"),
    [
        (
            "UPDATE journal_transactions SET description = 'altered' WHERE id = :journal",
            "journal_header_immutable",
        ),
        (
            "UPDATE journal_transactions SET sealed = false WHERE id = :journal",
            "journal_header_immutable",
        ),
        ("DELETE FROM journal_transactions WHERE id = :journal", "journal_header_immutable"),
        (
            "UPDATE journal_entries SET amount_cents = 1 WHERE id = :entry",
            "journal_entry_immutable",
        ),
        ("DELETE FROM journal_entries WHERE id = :entry", "journal_entry_immutable"),
        ("TRUNCATE journal_transactions CASCADE", "journal_header_immutable"),
        ("TRUNCATE journal_entries", "journal_entry_immutable"),
    ],
)
def test_mutations_to_committed_journals_are_rejected(factory, seeded, sql, constraint):
    run_id, accounts = seeded
    with factory.begin() as session:
        posted = JournalPostingService(session).post(simple(run_id, accounts))
    with factory() as session:
        with pytest.raises(IntegrityError) as error:
            session.execute(
                text(sql), {"journal": posted.transaction.id, "entry": posted.entries[0].id}
            )
        assert error.value.orig.diag.constraint_name == constraint
        session.rollback()


def test_concurrent_session_cannot_append_before_or_after_commit(factory, seeded):
    run_id, accounts = seeded

    def append(posted, constraint):
        with factory() as other:
            with pytest.raises(IntegrityError) as error:
                direct_line(other, run_id, posted.transaction.id, accounts["1000"], "debit", 100, 3)
            assert error.value.orig.diag.constraint_name == constraint
            other.rollback()

    with ThreadPoolExecutor(max_workers=1) as executor:
        with factory.begin() as session:
            posted = JournalPostingService(session).post(simple(run_id, accounts))
            executor.submit(append, posted, "fk_journal_entries_run_transaction").result(timeout=5)
        executor.submit(append, posted, "journal_entry_sealed_header").result(timeout=5)
    with factory() as session:
        assert len(JournalRepository(session).list_entries(run_id, posted.transaction.id)) == 2


def test_run_transition_wins_against_waiting_post(factory, seeded, isolated_journal_engine):
    run_id, accounts = seeded
    waiting = Queue(maxsize=1)

    def attempt_post():
        with factory.begin() as other:
            cached = other.get(BenchmarkRun, run_id)
            assert cached.status is RunStatus.INITIALIZING
            waiting.put(other.scalar(text("SELECT pg_backend_pid()")), timeout=5)
            JournalPostingService(other).post(simple(run_id, accounts))

    with ThreadPoolExecutor(max_workers=1) as executor:
        with factory.begin() as session:
            owner = session.scalar(text("SELECT pg_backend_pid()"))
            BenchmarkRunService(BenchmarkRunRepository(session)).transition(
                run_id, RunStatus.CANCELLED
            )
            future = executor.submit(attempt_post)
            waiter = waiting.get(timeout=5)
            with isolated_journal_engine.connect() as observer:
                check = text("SELECT :owner = ANY(pg_blocking_pids(:waiter))")
                deadline = monotonic() + 5
                while not observer.scalar(check, {"owner": owner, "waiter": waiter}):
                    if monotonic() >= deadline:
                        pytest.fail("Posting did not wait on the lifecycle transaction")
                    sleep(0.02)
        with pytest.raises(InvalidRunPostingStatusError, match="cancelled"):
            future.result(timeout=8)
    with factory() as session:
        assert_empty_journal(session)


def test_migration_rejects_legacy_imbalance_and_seals_balanced_history(
    isolated_journal_engine, alembic_config
):
    command.upgrade(alembic_config, PREVIOUS)
    factory = create_session_factory(isolated_journal_engine)
    with factory.begin() as session:
        run_id, accounts = seed_run(session)
        journal_id = direct_header(session, run_id)
        direct_line(session, run_id, journal_id, accounts["1000"], "debit", 100, 1)

    with pytest.raises(IntegrityError, match="migration blocked"):
        command.upgrade(alembic_config, "head")
    with isolated_journal_engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == PREVIOUS
        assert "sealed" not in {
            column["name"] for column in inspect(connection).get_columns("journal_transactions")
        }
        assert connection.scalar(text("SELECT count(*) FROM journal_entries")) == 1

    with factory.begin() as session:
        direct_line(session, run_id, journal_id, accounts["1100"], "credit", 100, 2)
    command.upgrade(alembic_config, "head")
    with factory() as session:
        assert session.get(JournalTransaction, journal_id).sealed
        assert [
            line.amount_cents
            for line in JournalRepository(session).list_entries(run_id, journal_id)
        ] == [100, 100]
