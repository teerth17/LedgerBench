"""PostgreSQL checks for chart initialization, isolation and constraints."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4

import pytest
from sqlalchemy import delete, text
from sqlalchemy.exc import IntegrityError

from ledgerbench.db.session import create_session_factory
from ledgerbench.ledger.accounts.defaults import DEFAULT_ACCOUNT_CODES, DEFAULT_ACCOUNTS
from ledgerbench.ledger.accounts.models import LedgerAccount
from ledgerbench.ledger.accounts.repository import LedgerAccountRepository
from ledgerbench.ledger.accounts.schemas import LedgerAccountRead
from ledgerbench.ledger.accounts.service import ChartOfAccountsService
from ledgerbench.ledger.exceptions import (
    ChartOfAccountsConflictError,
    InvalidRunAccountInitializationError,
    LedgerAccountNotFoundError,
)
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.schemas import BenchmarkRunCreate
from ledgerbench.runs.service import BenchmarkRunService

pytestmark = pytest.mark.integration

RUN_CONFIG = BenchmarkRunCreate(
    scenario_key="test-chart",
    scenario_version="1",
    model_provider="test",
    model_name="test-model",
    execution_mode="protected",
)


@pytest.fixture
def committed_runs(migrated_engine):
    factory = create_session_factory(migrated_engine)
    with factory.begin() as session:
        runs = BenchmarkRunService(BenchmarkRunRepository(session))
        ids = (runs.create(RUN_CONFIG).id, runs.create(RUN_CONFIG).id)
    try:
        yield factory, ids
    finally:
        with factory.begin() as session:
            session.execute(delete(LedgerAccount).where(LedgerAccount.run_id.in_(ids)))
            session.execute(delete(BenchmarkRun).where(BenchmarkRun.id.in_(ids)))


def test_initialization_and_idempotency_across_transactions(committed_runs):
    factory, (run_id, _) = committed_runs
    with factory.begin() as session:
        runs = BenchmarkRunService(BenchmarkRunRepository(session))
        runs.transition(run_id, RunStatus.INITIALIZING)
        chart = ChartOfAccountsService(session).initialize(run_id)
        assert len(chart) == 16
        ids = [account.id for account in chart]

    with factory.begin() as session:
        service = ChartOfAccountsService(session)
        repeated = service.initialize(run_id)
        assert [account.id for account in repeated] == ids
        stored = [
            LedgerAccountRead.model_validate(account) for account in service.list_accounts(run_id)
        ]
        assert [account.code for account in stored] == list(DEFAULT_ACCOUNT_CODES)
        for account, definition in zip(stored, DEFAULT_ACCOUNTS, strict=True):
            assert (
                account.model_dump(exclude={"id", "run_id", "created_at"})
                == definition.model_dump()
            )
            assert account.run_id == run_id
            assert account.created_at.utcoffset() == timedelta(0)


def test_same_codes_and_lookups_remain_run_scoped(committed_runs):
    factory, (first_run, second_run) = committed_runs
    with factory.begin() as session:
        service = ChartOfAccountsService(session)
        first = service.initialize(first_run)
        second = service.initialize(second_run)
        assert len(first) == len(second) == 16
        assert {account.id for account in first}.isdisjoint(account.id for account in second)
        first_cash = service.get_by_code(first_run, "1000")
        second_cash = service.get_by_code(second_run, "1000")
        assert first_cash.code == second_cash.code
        assert first_cash.id != second_cash.id
        assert service.get(first_run, first_cash.id) is first_cash
        with pytest.raises(LedgerAccountNotFoundError):
            service.get(second_run, first_cash.id)


def test_existing_match_is_kept_and_conflict_does_not_partially_initialize(committed_runs):
    factory, (first_run, second_run) = committed_runs
    with factory.begin() as session:
        repository = LedgerAccountRepository(session)
        match = LedgerAccount(run_id=first_run, **DEFAULT_ACCOUNTS[0].model_dump())
        fields = DEFAULT_ACCOUNTS[-1].model_dump() | {"name": "Conflicting name"}
        conflicting = LedgerAccount(run_id=second_run, **fields)
        repository.add(match)
        repository.add(conflicting)
        repository.flush()
        matching_id = match.id
        conflicting_id = conflicting.id

    with factory.begin() as session:
        chart = ChartOfAccountsService(session).initialize(first_run)
        assert len(chart) == 16
        assert chart[0].id == matching_id

    with pytest.raises(ChartOfAccountsConflictError), factory.begin() as session:
        ChartOfAccountsService(session).initialize(second_run)

    with factory() as session:
        stored = ChartOfAccountsService(session).list_accounts(second_run)
        assert [account.id for account in stored] == [conflicting_id]
        assert stored[0].name == "Conflicting name"


def test_initialization_rechecks_eligibility_after_a_concurrent_status_change(committed_runs):
    factory, (run_id, _) = committed_runs
    with factory() as stale_session:
        cached = stale_session.get(BenchmarkRun, run_id)
        assert cached.status is RunStatus.QUEUED
        with factory.begin() as updating_session:
            runs = BenchmarkRunService(BenchmarkRunRepository(updating_session))
            runs.transition(run_id, RunStatus.CANCELLED)
        service = ChartOfAccountsService(stale_session)
        with pytest.raises(InvalidRunAccountInitializationError, match="cancelled"):
            service.initialize(run_id)
        assert service.list_accounts(run_id) == []


def test_explicit_rollback_removes_uncommitted_accounts(committed_runs):
    factory, (run_id, _) = committed_runs
    with factory() as session:
        assert len(ChartOfAccountsService(session).initialize(run_id)) == 16
        session.rollback()

    with factory() as session:
        assert ChartOfAccountsService(session).list_accounts(run_id) == []


def test_failure_after_flushing_some_accounts_rolls_back(committed_runs, monkeypatch):
    factory, (run_id, _) = committed_runs
    stage = LedgerAccountRepository.add

    def fail_during_add(repository, account):
        stage(repository, account)
        if account.code == DEFAULT_ACCOUNT_CODES[2]:
            repository.flush()
            raise RuntimeError("synthetic failure after partial flush")

    monkeypatch.setattr(LedgerAccountRepository, "add", fail_during_add)
    with pytest.raises(RuntimeError, match="synthetic failure"), factory.begin() as session:
        ChartOfAccountsService(session).initialize(run_id)

    with factory() as session:
        assert ChartOfAccountsService(session).list_accounts(run_id) == []


_INSERT = text(
    "INSERT INTO ledger_accounts (id, run_id, code, name, account_type, normal_balance, currency) "
    "VALUES (:id, :run_id, :code, :name, :account_type, :normal_balance, :currency)"
)


def account_values(run_id):
    return {
        "id": uuid4(),
        "run_id": run_id,
        "code": "1000",
        "name": "Cash",
        "account_type": "asset",
        "normal_balance": "debit",
        "currency": "USD",
    }


@pytest.mark.parametrize(
    ("values", "constraint"),
    [
        ({"run_id": uuid4()}, "fk_ledger_accounts_run_id_benchmark_runs"),
        ({"account_type": "unknown"}, "ck_ledger_accounts_account_type"),
        ({"normal_balance": "none"}, "ck_ledger_accounts_normal_balance"),
        ({"normal_balance": "credit"}, "ck_ledger_accounts_type_normal_balance"),
        ({"currency": "EUR"}, "ck_ledger_accounts_currency"),
        ({"code": ""}, "ck_ledger_accounts_code_nonblank"),
        ({"code": "\u00a0\t"}, "ck_ledger_accounts_code_nonblank"),
        ({"name": ""}, "ck_ledger_accounts_name_nonblank"),
        ({"name": "\u2007\n"}, "ck_ledger_accounts_name_nonblank"),
    ],
)
def test_database_rejects_invalid_account_rows(committed_runs, migrated_engine, values, constraint):
    _, (run_id, _) = committed_runs
    with pytest.raises(IntegrityError) as error, migrated_engine.begin() as connection:
        connection.execute(_INSERT, account_values(run_id) | values)
    assert error.value.orig.diag.constraint_name == constraint


def test_database_rejects_duplicate_code_in_the_same_run(committed_runs, migrated_engine):
    _, (run_id, _) = committed_runs
    with pytest.raises(IntegrityError) as error, migrated_engine.begin() as connection:
        connection.execute(_INSERT, account_values(run_id))
        connection.execute(_INSERT, account_values(run_id))
    assert error.value.orig.diag.constraint_name == "uq_ledger_accounts_run_id_code"


def test_database_restricts_deleting_run_with_accounts(committed_runs):
    factory, (run_id, _) = committed_runs
    with factory.begin() as session:
        ChartOfAccountsService(session).initialize(run_id)
    with pytest.raises(IntegrityError) as error, factory.begin() as session:
        session.execute(delete(BenchmarkRun).where(BenchmarkRun.id == run_id))
    assert error.value.orig.diag.constraint_name == "fk_ledger_accounts_run_id_benchmark_runs"


def test_concurrent_initialization_waits_and_reuses_the_committed_accounts(
    committed_runs, migrated_engine
):
    factory, (run_id, _) = committed_runs
    waiting_pid = Queue(maxsize=1)

    def competing_initialization():
        with factory.begin() as session:
            session.execute(text("SET LOCAL statement_timeout = '10s'"))
            waiting_pid.put(session.scalar(text("SELECT pg_backend_pid()")), timeout=5)
            return [account.id for account in ChartOfAccountsService(session).initialize(run_id)]

    with ThreadPoolExecutor(max_workers=1) as executor:
        with factory.begin() as session:
            owner = session.scalar(text("SELECT pg_backend_pid()"))
            first_ids = [
                account.id for account in ChartOfAccountsService(session).initialize(run_id)
            ]
            waiter = executor.submit(competing_initialization)
            waiter_pid = waiting_pid.get(timeout=5)
            with migrated_engine.connect() as observer:
                check = text("SELECT :owner = ANY(pg_blocking_pids(:waiter))")
                deadline = monotonic() + 5
                while not observer.scalar(check, {"owner": owner, "waiter": waiter_pid}):
                    if monotonic() >= deadline:
                        pytest.fail("The competing initializer did not wait on the owning run")
                    sleep(0.02)
        assert waiter.result(timeout=8) == first_ids

    with factory() as session:
        persisted = ChartOfAccountsService(session).list_accounts(run_id)
        assert len(persisted) == len({account.code for account in persisted}) == 16
        assert [account.id for account in persisted] == first_ids
