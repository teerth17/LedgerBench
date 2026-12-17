"""PostgreSQL checks for structural journal persistence."""

from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from ledgerbench.db.session import create_session_factory
from ledgerbench.ledger.accounts.service import ChartOfAccountsService
from ledgerbench.ledger.journal.models import JournalEntry, JournalTransaction
from ledgerbench.ledger.journal.schemas import JournalEntryCreate, JournalTransactionCreate
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.schemas import BenchmarkRunCreate
from ledgerbench.runs.service import BenchmarkRunService

pytestmark = pytest.mark.integration

RUN_CONFIG = BenchmarkRunCreate(
    scenario_key="test-journal",
    scenario_version="1",
    model_provider="test",
    model_name="test-model",
    execution_mode="protected",
)


def create_run(session):
    return BenchmarkRunService(BenchmarkRunRepository(session)).create(RUN_CONFIG)


def create_header(session, run_id, **changes):
    fields = {
        "run_id": run_id,
        "transaction_type": "invoice",
        "description": "Synthetic invoice",
        "actor_type": "system",
    }
    header = JournalTransaction(**JournalTransactionCreate(**(fields | changes)).model_dump())
    session.add(header)
    session.flush()
    return header


def make_line(header, account, entry_type, amount_cents, line_number):
    payload = JournalEntryCreate(
        run_id=header.run_id,
        transaction_id=header.id,
        account_id=account.id,
        entry_type=entry_type,
        amount_cents=amount_cents,
        line_number=line_number,
    )
    return JournalEntry(**payload.model_dump())


@pytest.fixture
def journal_session(migrated_engine):
    with create_session_factory(migrated_engine)() as session:
        yield session


@pytest.fixture
def journal_context(journal_session):
    run = create_run(journal_session)
    chart = {
        account.code: account
        for account in ChartOfAccountsService(journal_session).initialize(run.id)
    }
    header = create_header(journal_session, run.id)
    return journal_session, header, chart


@pytest.mark.parametrize("compound", [False, True], ids=["simple", "compound"])
def test_journal_rows_persist_and_load_in_line_order(journal_context, compound):
    session, header, chart = journal_context
    expected = [("1100", "debit", 10_000), ("4000", "credit", 10_000)]
    if compound:
        expected = [("1100", "debit", 10_000), ("4000", "credit", 7_500), ("4100", "credit", 2_500)]

    lines = [
        make_line(header, chart[code], kind, cents, line_number)
        for line_number, (code, kind, cents) in enumerate(expected, start=1)
    ]
    header_id, run_id = header.id, header.run_id
    session.add_all(reversed(lines))
    session.flush()
    session.expunge_all()

    loaded = session.get(JournalTransaction, header_id)
    assert loaded.run.id == run_id
    assert loaded.currency == "USD"
    assert loaded.created_at.utcoffset() == timedelta(0)
    assert [line.line_number for line in loaded.entries] == list(range(1, len(expected) + 1))
    assert [
        (line.account.code, line.entry_type.value, line.amount_cents) for line in loaded.entries
    ] == expected
    assert all(line.run_id == run_id and line.transaction is loaded for line in loaded.entries)


def test_idempotency_key_can_repeat_within_a_run(journal_session):
    run = create_run(journal_session)
    first = create_header(journal_session, run.id, idempotency_key="same-key")
    second = create_header(journal_session, run.id, idempotency_key="same-key")
    assert first.id != second.id
    assert first.idempotency_key == second.idempotency_key


_INSERT_HEADER = text(
    "INSERT INTO journal_transactions "
    "(id, run_id, transaction_type, description, currency, actor_type, tool_call_id, idempotency_key) "
    "VALUES (:id, :run_id, :transaction_type, :description, :currency, :actor_type, "
    ":tool_call_id, :idempotency_key)"
)
_INSERT_ENTRY = text(
    "INSERT INTO journal_entries (id, run_id, transaction_id, account_id, entry_type, amount_cents, "
    "line_number) VALUES (:id, :run_id, :transaction_id, :account_id, :entry_type, :amount_cents, "
    ":line_number)"
)


def entry_values(header, account):
    return {
        "id": uuid4(),
        "run_id": header.run_id,
        "transaction_id": header.id,
        "account_id": account.id,
        "entry_type": "debit",
        "amount_cents": 100,
        "line_number": 1,
    }


def test_composite_references_reject_cross_run_entities(journal_context):
    session, first_header, first_chart = journal_context
    second_run = create_run(session)
    second_chart = {
        account.code: account
        for account in ChartOfAccountsService(session).initialize(second_run.id)
    }
    second_header = create_header(session, second_run.id)

    attempts = (
        (entry_values(first_header, second_chart["1000"]), "fk_journal_entries_run_account"),
        (
            entry_values(first_header, first_chart["1000"]) | {"transaction_id": second_header.id},
            "fk_journal_entries_run_transaction",
        ),
    )
    for values, constraint in attempts:
        with pytest.raises(IntegrityError) as error, session.begin_nested():
            session.execute(_INSERT_ENTRY, values)
        assert error.value.orig.diag.constraint_name == constraint


@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"run_id": uuid4()}, "fk_journal_transactions_run_benchmark_runs"),
        ({"transaction_type": "unknown"}, "ck_journal_transactions_transaction_type"),
        ({"actor_type": "robot"}, "ck_journal_transactions_actor_type"),
        ({"currency": "EUR"}, "ck_journal_transactions_currency"),
        ({"description": ""}, "ck_journal_transactions_description_nonblank"),
        ({"description": " \u00a0\t"}, "ck_journal_transactions_description_nonblank"),
        ({"tool_call_id": "\t"}, "ck_journal_transactions_tool_call_id_nonblank"),
        ({"idempotency_key": ""}, "ck_journal_transactions_idempotency_key_nonblank"),
    ],
)
def test_database_rejects_invalid_transaction_headers(journal_session, changes, constraint):
    run = create_run(journal_session)
    valid = {
        "id": uuid4(),
        "run_id": run.id,
        "transaction_type": "invoice",
        "description": "Synthetic invoice",
        "currency": "USD",
        "actor_type": "system",
        "tool_call_id": None,
        "idempotency_key": None,
    }
    with pytest.raises(IntegrityError) as error, journal_session.begin_nested():
        journal_session.execute(_INSERT_HEADER, valid | changes)
    assert error.value.orig.diag.constraint_name == constraint


@pytest.mark.parametrize(
    ("changes", "constraint"),
    [
        ({"transaction_id": uuid4()}, "fk_journal_entries_run_transaction"),
        ({"account_id": uuid4()}, "fk_journal_entries_run_account"),
        ({"entry_type": "other"}, "ck_journal_entries_entry_type"),
        ({"amount_cents": 0}, "ck_journal_entries_amount_positive"),
        ({"amount_cents": -1}, "ck_journal_entries_amount_positive"),
        ({"line_number": 0}, "ck_journal_entries_line_positive"),
        ({"line_number": -1}, "ck_journal_entries_line_positive"),
    ],
)
def test_database_rejects_invalid_entry_rows(journal_context, changes, constraint):
    session, header, chart = journal_context
    with pytest.raises(IntegrityError) as error, session.begin_nested():
        session.execute(_INSERT_ENTRY, entry_values(header, chart["1000"]) | changes)
    assert error.value.orig.diag.constraint_name == constraint


def test_line_number_is_unique_within_each_transaction(journal_context):
    session, header, chart = journal_context
    session.execute(_INSERT_ENTRY, entry_values(header, chart["1000"]))
    with pytest.raises(IntegrityError) as error, session.begin_nested():
        session.execute(_INSERT_ENTRY, entry_values(header, chart["4000"]))
    assert error.value.orig.diag.constraint_name == "uq_journal_entries_run_transaction_line"

    another = create_header(session, header.run_id)
    session.execute(_INSERT_ENTRY, entry_values(another, chart["1000"]))


@pytest.mark.parametrize(
    ("parent", "constraint"),
    [
        ("header", "fk_journal_entries_run_transaction"),
        ("account", "fk_journal_entries_run_account"),
    ],
)
def test_restricts_deleting_a_header_or_account_referenced_by_a_line(
    journal_context, parent, constraint
):
    session, header, chart = journal_context
    account = chart["1100"]
    session.execute(_INSERT_ENTRY, entry_values(header, account))

    with pytest.raises(IntegrityError) as error, session.begin_nested():
        session.delete(header if parent == "header" else account)
        session.flush()
    assert error.value.orig.diag.constraint_name == constraint


def test_restricts_deleting_a_run_with_journal_history(journal_session):
    run = create_run(journal_session)
    create_header(journal_session, run.id)
    with pytest.raises(IntegrityError) as error, journal_session.begin_nested():
        journal_session.delete(run)
        journal_session.flush()
    assert error.value.orig.diag.constraint_name == "fk_journal_transactions_run_benchmark_runs"
    assert journal_session.get(BenchmarkRun, run.id) is run


def test_explicit_rollback_removes_uncommitted_header_and_entry(journal_context):
    session, header, chart = journal_context
    line = make_line(header, chart["1100"], "debit", 100, 1)
    session.add(line)
    session.flush()
    header_id, entry_id = header.id, line.id

    session.rollback()
    assert session.get(JournalTransaction, header_id) is None
    assert session.get(JournalEntry, entry_id) is None


def test_failed_insert_does_not_commit_partial_journal_state(journal_context):
    session, header, chart = journal_context
    line = make_line(header, chart["1100"], "debit", 100, 1)
    session.add(line)
    session.flush()
    header_id, entry_id = header.id, line.id

    with pytest.raises(IntegrityError) as error:
        session.execute(_INSERT_ENTRY, entry_values(header, chart["4000"]) | {"amount_cents": 0})
    assert error.value.orig.diag.constraint_name == "ck_journal_entries_amount_positive"

    session.rollback()
    assert session.get(JournalTransaction, header_id) is None
    assert session.get(JournalEntry, entry_id) is None
