"""Exercise immutable journal reversals and their migration on disposable PostgreSQL."""

from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4

import pytest
from alembic import command
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from support.ledger_database import seed_legacy_journal_run

from ledgerbench.db.session import create_session_factory
from ledgerbench.ledger.accounts.service import ChartOfAccountsService
from ledgerbench.ledger.balances.service import LedgerBalanceService
from ledgerbench.ledger.exceptions import (
    InvalidJournalPostingError,
    InvalidRunPostingStatusError,
    JournalAlreadyReversedError,
    JournalReversalNotAllowedError,
    JournalTransactionNotFoundError,
)
from ledgerbench.ledger.journal.models import JournalEntry, JournalTransaction
from ledgerbench.ledger.journal.repository import JournalRepository
from ledgerbench.ledger.journal.reversal import JournalReversalService
from ledgerbench.ledger.journal.schemas import JournalPostingRequest, JournalReversalRequest
from ledgerbench.ledger.journal.service import JournalPostingService
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.schemas import BenchmarkRunCreate
from ledgerbench.runs.service import BenchmarkRunService

pytestmark = pytest.mark.integration
PREVIOUS = "692f7a13d4ce"
HEAD = "1f8a32cb7e64"
SIMPLE = ((1, "1000", "debit", 40_000), (2, "1100", "credit", 40_000))
COMPOUND = ((1, "1000", "debit", 9700), (2, "5100", "debit", 300), (3, "1100", "credit", 10_000))


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


def seed_run(session, *, mode="protected", status=RunStatus.INITIALIZING):
    runs = BenchmarkRunService(BenchmarkRunRepository(session))
    run = runs.create(
        BenchmarkRunCreate(
            scenario_key="test-reversal",
            scenario_version="1",
            model_provider="synthetic",
            model_name="test",
            execution_mode=mode,
        )
    )
    chart = ChartOfAccountsService(session).initialize(run.id)
    runs.transition(run.id, RunStatus.INITIALIZING)
    if status is RunStatus.RUNNING:
        runs.transition(run.id, status)
    return run.id, {account.code: account.id for account in chart}


def post(session, seeded, lines=SIMPLE):
    run_id, accounts = seeded
    return JournalPostingService(session).post(
        JournalPostingRequest(
            run_id=run_id,
            description="Synthetic original",
            transaction_type="adjustment",
            actor_type="system",
            idempotency_key="shared-key",
            lines=[
                dict(account_id=accounts[code], entry_type=side, amount_cents=cents)
                for _, code, side, cents in lines
            ],
        )
    )


def request_for(run_id, original_id):
    return JournalReversalRequest(
        run_id=run_id,
        original_transaction_id=original_id,
        reason="Correct synthetic accounting",
        actor_type="human",
        tool_call_id="correction-tool",
        idempotency_key="shared-key",
    )


@pytest.fixture
def existing(factory):
    with factory.begin() as session:
        seeded = seed_run(session)
        return seeded, post(session, seeded)


def counts(session):
    return (
        session.scalar(select(func.count()).select_from(JournalTransaction)),
        session.scalar(select(func.count()).select_from(JournalEntry)),
    )


@pytest.mark.parametrize(
    ("lines", "status", "mode", "gross"),
    [
        (SIMPLE, RunStatus.INITIALIZING, "protected", 80_000),
        (COMPOUND, RunStatus.RUNNING, "unprotected", 20_000),
    ],
)
def test_reversal_audit_and_financial_reports(factory, lines, status, mode, gross):
    with factory.begin() as session:
        seeded = seed_run(session, mode=mode, status=status)
        original = post(session, seeded, lines)
    run_id, accounts = seeded
    original_id = original.transaction.id
    with factory.begin() as session:
        result = JournalReversalService(session).reverse(request_for(run_id, original_id)).reversal

    with factory() as session:
        audit_service = JournalReversalService(session)
        audit = audit_service.get_audit_record(run_id, original_id)
        assert audit.is_reversed and audit.original == original and audit.reversal == result
        assert audit == audit_service.get_audit_record(run_id, result.transaction.id)
        assert counts(session) == (2, len(lines) * 2)
        assert result.transaction.reversal_reason == "Correct synthetic accounting"
        assert result.transaction.reversal_of_transaction_id == original_id
        assert (
            result.transaction.actor_type == "human"
            and result.transaction.tool_call_id == "correction-tool"
        )
        assert (
            result.transaction.idempotency_key
            == original.transaction.idempotency_key
            == "shared-key"
        )
        for line, inverse in zip(original.entries, result.entries, strict=True):
            assert (line.account_id, line.line_number, line.amount_cents) == (
                inverse.account_id,
                inverse.line_number,
                inverse.amount_cents,
            )
            assert line.entry_type != inverse.entry_type and line.id != inverse.id
        service = LedgerBalanceService(session)
        cash = service.get_account_balance(run_id, accounts["1000"])
        assert cash.total_debit_cents == cash.total_credit_cents == lines[0][3]
        assert all(
            account.balance_cents == 0 for account in service.get_run_balances(run_id).accounts
        )
        trial = service.get_trial_balance(run_id)
        assert (
            trial.is_balanced
            and trial.total_debit_balance_cents == trial.total_credit_balance_cents == 0
        )
        assert trial.total_posted_debit_cents == trial.total_posted_credit_cents == gross
        summary = service.get_financial_summary(run_id)
        assert summary.accounting_equation_balanced and summary.net_income_cents == 0
        assert {
            item.transaction_id
            for item in service.get_account_history(run_id, accounts["1000"]).items
        } == {original_id, result.transaction.id}


@pytest.mark.parametrize("skip_precheck", [False, True])
def test_duplicate_reversal_and_unique_conflict_translation(
    factory, existing, monkeypatch, skip_precheck
):
    (run_id, _), original = existing
    request = request_for(run_id, original.transaction.id)
    with factory.begin() as session:
        JournalReversalService(session).reverse(request)
    if skip_precheck:
        monkeypatch.setattr(JournalRepository, "get_reversal", lambda *_: None)

    with factory.begin() as session:
        service = JournalReversalService(session)
        with pytest.raises(JournalAlreadyReversedError):
            service.reverse(request)
        assert service.get_audit_record(run_id, original.transaction.id).original == original
        assert counts(session) == (2, 4)


@pytest.mark.parametrize("direct", [False, True])
def test_concurrent_reversal_serializes_before_writing(
    factory, existing, isolated_journal_engine, direct
):
    (run_id, accounts), original = existing
    request = request_for(run_id, original.transaction.id)
    started = Queue()

    def competing_reversal():
        with factory.begin() as session:
            started.put(session.scalar(text("SELECT pg_backend_pid()")))
            if direct:
                with pytest.raises(IntegrityError) as failure, session.begin_nested():
                    raw_header(
                        session,
                        run_id,
                        kind="reversal",
                        original=original.transaction.id,
                        reason="Duplicate",
                    )
                assert (
                    failure.value.orig.diag.constraint_name
                    == "uq_journal_transactions_run_reversal_of"
                )
            else:
                with pytest.raises(JournalAlreadyReversedError):
                    JournalReversalService(session).reverse(request)

    with ThreadPoolExecutor(max_workers=1) as pool, factory() as winner:
        result = JournalReversalService(winner).reverse(request)
        winner_pid = winner.scalar(text("SELECT pg_backend_pid()"))
        competing = pool.submit(competing_reversal)
        try:
            contender_pid = started.get(timeout=3)
            deadline = monotonic() + 4
            with isolated_journal_engine.connect() as observer:
                while winner_pid not in observer.scalar(
                    text("SELECT pg_blocking_pids(:pid)"), {"pid": contender_pid}
                ):
                    if monotonic() >= deadline:
                        pytest.fail("Competing reversal did not block behind the run lock")
                    sleep(0.01)
            winner.commit()
            competing.result(timeout=5)
        finally:
            winner.rollback()

    with factory() as session:
        assert counts(session) == (2, 4)
        audit = JournalReversalService(session).get_audit_record(
            run_id, result.reversal.transaction.id
        )
        assert audit.original == original and audit.reversal == result.reversal
        assert (
            LedgerBalanceService(session)
            .get_account_balance(run_id, accounts["1000"])
            .balance_cents
            == 0
        )


def raw_header(session, run_id, *, kind="adjustment", **metadata):
    params = dict(id=uuid4(), run_id=run_id, kind=kind) | metadata
    if "original" in params or "reason" in params:
        session.execute(
            text(
                "INSERT INTO journal_transactions "
                "(id, run_id, transaction_type, description, actor_type, reversal_of_transaction_id, reversal_reason) "
                "VALUES (:id, :run_id, :kind, 'Synthetic SQL journal', 'system', :original, :reason)"
            ),
            {"original": None, "reason": None} | params,
        )
    else:
        session.execute(
            text(
                "INSERT INTO journal_transactions (id, run_id, transaction_type, description, actor_type) "
                "VALUES (:id, :run_id, :kind, 'Synthetic SQL journal', 'system')"
            ),
            params,
        )
    return params["id"]


def raw_lines(session, seeded, journal_id, lines):
    run_id, accounts = seeded
    for number, code, side, amount in lines:
        session.execute(
            text(
                "INSERT INTO journal_entries "
                "(id, run_id, transaction_id, account_id, entry_type, amount_cents, line_number) "
                "VALUES (:id, :run_id, :journal_id, :account, :side, :amount, :number)"
            ),
            dict(
                id=uuid4(),
                run_id=run_id,
                journal_id=journal_id,
                account=accounts[code],
                side=side,
                amount=amount,
                number=number,
            ),
        )


def seal(session, journal_id):
    session.execute(
        text("UPDATE journal_transactions SET sealed = true WHERE id = :id"), {"id": journal_id}
    )


def inverse(lines):
    return tuple(
        (number, code, "credit" if side == "debit" else "debit", amount)
        for number, code, side, amount in lines
    )


def test_cross_run_reversal_and_audit_rejected(factory, existing):
    _, original = existing
    original_id = original.transaction.id
    with factory.begin() as session:
        other_run, _ = seed_run(session)
        service = JournalReversalService(session)
        with pytest.raises(JournalTransactionNotFoundError):
            service.reverse(request_for(other_run, original_id))
        with pytest.raises(JournalTransactionNotFoundError):
            service.get_audit_record(other_run, original_id)
        with pytest.raises(IntegrityError) as failure, session.begin_nested():
            raw_header(
                session, other_run, kind="reversal", original=original_id, reason="Wrong run"
            )
        assert failure.value.orig.diag.constraint_name == "fk_journal_transactions_run_reversal_of"
        assert counts(session) == (1, 2)


@pytest.mark.parametrize(
    ("case", "constraint"),
    [
        ("missing_original", "ck_journal_transactions_reversal_metadata"),
        ("missing_reason", "ck_journal_transactions_reversal_metadata"),
        ("blank_reason", "ck_journal_transactions_reversal_metadata"),
        ("long_reason", "ck_journal_transactions_reversal_metadata"),
        ("ordinary_metadata", "ck_journal_transactions_reversal_metadata"),
        ("self", "ck_journal_transactions_reversal_not_self"),
        ("nonexistent_original", "fk_journal_transactions_run_reversal_of"),
        ("unsealed_original", "journal_reversal_valid_original"),
        ("reversal_original", "journal_reversal_valid_original"),
        ("changed_amounts", "journal_reversal_inverse_lines"),
        ("different_account", "journal_reversal_inverse_lines"),
        ("wrong_directions", "journal_reversal_inverse_lines"),
        ("missing_lines", "journal_reversal_inverse_lines"),
        ("extra_lines", "journal_reversal_inverse_lines"),
        ("renumbered_line", "journal_reversal_inverse_lines"),
        ("unsealed_reversal", "journal_transaction_sealed"),
    ],
)
def test_invalid_direct_sql_cannot_commit(factory, existing, case, constraint):
    seeded, original = existing
    run_id, _ = seeded
    original_id = original.transaction.id
    with pytest.raises(IntegrityError) as failure, factory.begin() as session:
        header_id, reason, kind = uuid4(), "Synthetic direct reversal", "reversal"
        lines = inverse(SIMPLE)
        if case == "missing_original":
            original_id = None
        elif case == "missing_reason":
            reason = None
        elif case == "blank_reason":
            reason = " \t\u00a0"
        elif case == "long_reason":
            reason = "a" * 1001
        elif case == "ordinary_metadata":
            kind = "adjustment"
        elif case == "self":
            original_id = header_id
        elif case == "nonexistent_original":
            original_id = uuid4()
        elif case == "unsealed_original":
            original_id = raw_header(session, run_id)
            raw_lines(session, seeded, original_id, SIMPLE)
            with pytest.raises(JournalReversalNotAllowedError):
                JournalReversalService(session).reverse(request_for(run_id, original_id))
        elif case == "reversal_original":
            reversal = (
                JournalReversalService(session).reverse(request_for(run_id, original_id)).reversal
            )
            original_id, lines = reversal.transaction.id, SIMPLE
            with pytest.raises(JournalReversalNotAllowedError):
                JournalReversalService(session).reverse(request_for(run_id, original_id))
        elif case == "changed_amounts":
            lines = tuple((number, code, side, amount + 1) for number, code, side, amount in lines)
        elif case == "different_account":
            lines = ((1, "4000", "credit", 40_000), lines[1])
        elif case == "wrong_directions":
            lines = SIMPLE
        elif case == "missing_lines":
            original_id = post(session, seeded, COMPOUND).transaction.id
            lines = ((1, "1000", "credit", 10_000), (3, "1100", "debit", 10_000))
        elif case == "extra_lines":
            lines += ((3, "1000", "credit", 1), (4, "1100", "debit", 1))
        elif case == "renumbered_line":
            lines = (lines[0], (3, "1100", "debit", 40_000))
        reversal_id = raw_header(
            session, run_id, id=header_id, kind=kind, original=original_id, reason=reason
        )
        raw_lines(session, seeded, reversal_id, lines)
        if case != "unsealed_reversal":
            seal(session, reversal_id)
        else:
            service = JournalReversalService(session)
            assert not service.get_audit_record(run_id, original_id).is_reversed
            with pytest.raises(JournalTransactionNotFoundError):
                service.get_audit_record(run_id, reversal_id)
    assert failure.value.orig.diag.constraint_name == constraint
    with factory() as session:
        assert counts(session) == (1, 2)


def test_rollback_keeps_original_and_allows_retry(factory, existing):
    (run_id, accounts), original = existing
    original_id = original.transaction.id
    request = request_for(run_id, original_id)
    with factory() as caller, factory() as independent:
        service = JournalReversalService(caller)
        service.reverse(request)
        assert service.get_audit_record(run_id, original_id).is_reversed
        assert (
            not JournalReversalService(independent)
            .get_audit_record(run_id, original_id)
            .is_reversed
        )
        caller.rollback()
        assert service.get_audit_record(run_id, original_id).original == original
        assert counts(caller) == (1, 2)
        assert (
            LedgerBalanceService(caller).get_account_balance(run_id, accounts["1000"]).balance_cents
            == 40_000
        )
        service.reverse(request)
        caller.commit()
        assert JournalReversalService(independent).get_audit_record(run_id, original_id).is_reversed


def test_failed_reversal_rolls_back_header_and_preserves_caller_work(
    factory, existing, monkeypatch
):
    (run_id, _), original = existing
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
            JournalReversalService(session).reverse(request_for(run_id, original.transaction.id))
        assert counts(session) == (1, 2)
    with factory() as session:
        assert session.get(BenchmarkRun, unrelated_run) is not None
        assert counts(session) == (1, 2)


def test_terminal_run_remains_auditable_without_new_reversals(factory, existing):
    seeded, original = existing
    run_id, _ = seeded
    with factory.begin() as session:
        other = post(session, seeded)
        JournalReversalService(session).reverse(request_for(run_id, original.transaction.id))
        BenchmarkRunService(BenchmarkRunRepository(session)).transition(run_id, RunStatus.CANCELLED)
    with factory.begin() as session:
        service = JournalReversalService(session)
        with pytest.raises(InvalidRunPostingStatusError):
            service.reverse(request_for(run_id, other.transaction.id))
        assert service.get_audit_record(run_id, original.transaction.id).is_reversed
        assert not service.get_audit_record(run_id, other.transaction.id).is_reversed


def test_original_and_reversal_remain_immutable(factory, existing):
    (run_id, _), original = existing
    original_id = original.transaction.id
    with factory.begin() as session:
        reversal = (
            JournalReversalService(session).reverse(request_for(run_id, original_id)).reversal
        )
    reversal_id = reversal.transaction.id
    changes = [
        (
            "UPDATE journal_transactions SET description = 'altered' WHERE id = :id",
            original_id,
            "journal_header_immutable",
        ),
        (
            "UPDATE journal_entries SET amount_cents = 1 WHERE transaction_id = :id",
            original_id,
            "journal_entry_immutable",
        ),
        (
            "UPDATE journal_transactions SET reversal_reason = 'altered' WHERE id = :id",
            reversal_id,
            "journal_header_immutable",
        ),
        (
            "UPDATE journal_transactions SET reversal_of_transaction_id = NULL WHERE id = :id",
            reversal_id,
            "journal_header_immutable",
        ),
        (
            "DELETE FROM journal_entries WHERE transaction_id = :id",
            reversal_id,
            "journal_entry_immutable",
        ),
    ]
    with factory() as session:
        for sql, journal_id, constraint in changes:
            with pytest.raises(IntegrityError) as failure, session.begin_nested():
                session.execute(text(sql), {"id": journal_id})
            assert failure.value.orig.diag.constraint_name == constraint
        dirty = session.get(JournalTransaction, reversal_id)
        dirty.reversal_reason = "Unflushed modification"
        audit = JournalReversalService(session).get_audit_record(run_id, original_id)
        assert dirty in session.dirty and audit.original == original and audit.reversal == reversal


def test_limits_and_nonsequential_line_numbers(factory):
    maximum = 2**63 - 1
    lines = ((3, "1000", "debit", maximum), (7, "1100", "credit", maximum))
    with factory.begin() as session:
        seeded = seed_run(session)
        run_id, _ = seeded
        original_id = raw_header(session, run_id)
        raw_lines(session, seeded, original_id, lines)
        seal(session, original_id)
        result = JournalReversalService(session).reverse(request_for(run_id, original_id))
        assert [
            (entry.line_number, entry.entry_type.value, entry.amount_cents)
            for entry in result.reversal.entries
        ] == [(3, "credit", maximum), (7, "debit", maximum)]
    with factory() as session:
        trial = LedgerBalanceService(session).get_trial_balance(run_id)
        assert trial.total_posted_debit_cents == trial.total_posted_credit_cents == maximum * 2
        assert trial.total_debit_balance_cents == trial.total_credit_balance_cents == 0


def test_migration_preserves_ordinary_journals_and_refuses_audit_loss(
    isolated_journal_engine, alembic_config
):
    command.upgrade(alembic_config, PREVIOUS)
    factory = create_session_factory(isolated_journal_engine)
    with factory.begin() as session:
        seeded = seed_legacy_journal_run(session, "test-reversal")
        run_id, _ = seeded
        ordinary = raw_header(session, run_id)
        raw_lines(session, seeded, ordinary, SIMPLE)
        seal(session, ordinary)
    command.upgrade(alembic_config, HEAD)
    with isolated_journal_engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == HEAD
        assert connection.execute(
            text(
                "SELECT sealed, reversal_of_transaction_id FROM journal_transactions WHERE id = :id"
            ),
            {"id": ordinary},
        ).one() == (True, None)
    command.upgrade(alembic_config, "head")
    with factory() as session:
        before = JournalReversalService(session).get_audit_record(run_id, ordinary)
        assert before.original.transaction.sealed and len(before.original.entries) == 2

    command.downgrade(alembic_config, PREVIOUS)
    with isolated_journal_engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == PREVIOUS
    command.upgrade(alembic_config, "head")
    with factory.begin() as session:
        service = JournalReversalService(session)
        assert service.get_audit_record(run_id, ordinary) == before
        result = service.reverse(request_for(run_id, ordinary))

    with pytest.raises(IntegrityError, match="audit metadata would be lost"):
        command.downgrade(alembic_config, PREVIOUS)
    with isolated_journal_engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == (
            ScriptDirectory.from_config(alembic_config).get_current_head()
        )
    with factory() as session:
        assert (
            JournalReversalService(session).get_audit_record(run_id, ordinary).reversal
            == result.reversal
        )


def test_migration_rejects_legacy_reversal_without_rewriting_it(
    isolated_journal_engine, alembic_config
):
    command.upgrade(alembic_config, PREVIOUS)
    factory = create_session_factory(isolated_journal_engine)
    with factory.begin() as session:
        seeded = seed_legacy_journal_run(session, "test-reversal")
        legacy = raw_header(session, seeded[0], kind="reversal")
        raw_lines(session, seeded, legacy, SIMPLE)
        seal(session, legacy)

    with pytest.raises(IntegrityError, match="legacy journals of type reversal"):
        command.upgrade(alembic_config, HEAD)
    with isolated_journal_engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == PREVIOUS
        assert connection.execute(
            text("SELECT transaction_type, sealed FROM journal_transactions WHERE id = :id"),
            {"id": legacy},
        ).one() == ("reversal", True)
