"""Generated, stateful, and failure-path reconciliation against PostgreSQL."""

from contextlib import ExitStack, contextmanager
from random import Random
from time import perf_counter
from uuid import uuid4

import pytest
from alembic import command
from hypothesis import given
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)
from sqlalchemy import event, text
from sqlalchemy.exc import DataError
from support.ledger_database import (
    assert_audit,
    new_run,
    post_and_record,
    reconcile,
    reverse_and_record,
)
from support.ledger_profiles import current_budget, database_settings
from support.ledger_reference import ACCOUNT_KINDS, Line
from support.ledger_strategies import (
    BALANCED,
    BOUNDARIES,
    MAX_CENTS,
    MODES,
    UNBALANCED,
    Posting,
    pair,
    run_histories,
)

from ledgerbench.db.session import create_session_factory
from ledgerbench.ledger.balances.service import LedgerBalanceService
from ledgerbench.ledger.exceptions import (
    InvalidJournalAccountError,
    InvalidJournalPostingError,
    JournalAlreadyReversedError,
    JournalTransactionNotFoundError,
    LedgerAccountNotFoundError,
    UnbalancedJournalTransactionError,
)
from ledgerbench.ledger.journal.models import JournalTransaction
from ledgerbench.ledger.journal.repository import JournalRepository
from ledgerbench.ledger.journal.reversal import JournalReversalService
from ledgerbench.ledger.journal.service import JournalPostingService
from ledgerbench.runs.models import BenchmarkRun

pytestmark = pytest.mark.integration


@pytest.fixture
def database(journal_schema, alembic_config):
    @contextmanager
    def open_database():
        with journal_schema() as engine:
            command.upgrade(alembic_config, "head")
            yield create_session_factory(engine), engine

    return open_database


def assert_cross_run_rejection(session, receiving, foreign, transaction_id):
    balance = LedgerBalanceService(session)
    journals = JournalReversalService(session)
    foreign_cash = foreign.accounts["1000"]
    with pytest.raises(LedgerAccountNotFoundError):
        balance.get_account_balance(receiving.run_id, foreign_cash)
    with pytest.raises(LedgerAccountNotFoundError):
        balance.get_account_history(receiving.run_id, foreign_cash)
    with pytest.raises(JournalTransactionNotFoundError):
        journals.get_audit_record(receiving.run_id, transaction_id)
    with pytest.raises(JournalTransactionNotFoundError):
        journals.reverse(receiving.reversal_request(transaction_id))
    request = Posting(pair(5, "1000", "4000")).request(
        receiving.run_id, receiving.accounts | {"1000": foreign_cash}
    )
    with pytest.raises(InvalidJournalAccountError):
        JournalPostingService(session).post(request)


@pytest.mark.property
def test_generated_committed_histories_match_reference(database):
    budget = current_budget()

    @database_settings(budget.database_examples)
    @given(run_histories(budget.history_size))
    def verify(histories):
        with database() as (factory, _):
            with factory.begin() as session:
                runs = tuple(new_run(session, mode) for mode in MODES)
            assert set(runs[0].accounts.values()).isdisjoint(runs[1].accounts.values())
            anchor_ids = [
                post_and_record(factory, run, Posting(pair(amount, "1000", "3000")))
                for amount, run in zip((MAX_CENTS, MAX_CENTS - 1), runs, strict=True)
            ]
            for run, history in zip(runs, histories, strict=True):
                for posting, reverse in history:
                    posted = post_and_record(factory, run, posting)
                    if reverse:
                        reversed_id = reverse_and_record(factory, run, posted)
                        with factory() as session:
                            assert_audit(session, run, posted, reversed_id)

            with factory.begin() as session:
                for run in runs:
                    reconcile(session, run, individual=True)
                assert_cross_run_rejection(session, runs[0], runs[1], anchor_ids[1])
                assert_cross_run_rejection(session, runs[1], runs[0], anchor_ids[0])
                for run in runs:
                    reconcile(session, run)

    verify()


class LedgerMachine(RuleBasedStateMachine):
    def __init__(self, database):
        super().__init__()
        with ExitStack() as setup:
            self.factory, _ = setup.enter_context(database())
            with self.factory.begin() as session:
                self.runs = tuple(new_run(session, mode) for mode in MODES)
            self.cleanup = setup.pop_all()
        self.active = 0

    @property
    def run_state(self):
        return self.runs[self.active]

    def teardown(self):
        self.cleanup.close()

    @rule()
    def switch_run(self):
        self.active = 1 - self.active

    @rule(posting=BALANCED)
    def post(self, posting):
        post_and_record(self.factory, self.run_state, posting)

    @rule(posting=UNBALANCED)
    def reject_unbalanced(self, posting):
        with pytest.raises(UnbalancedJournalTransactionError):
            post_and_record(self.factory, self.run_state, posting)

    @rule(posting=BALANCED)
    def roll_back_posting(self, posting):
        post_and_record(self.factory, self.run_state, posting, rollback=True)

    def reversible_ids(self):
        reference = self.run_state.expected
        excluded = reference.reversals.keys() | reference.reversals.values()
        return tuple(key for key in reference.transactions if key not in excluded)

    @precondition(lambda self: bool(self.reversible_ids()))
    @rule(data=st.data(), rollback=st.booleans())
    def reverse(self, data, rollback):
        original_id = data.draw(st.sampled_from(self.reversible_ids()), label="original journal")
        reversal_id = reverse_and_record(
            self.factory, self.run_state, original_id, rollback=rollback
        )
        with self.factory() as session:
            if rollback:
                with pytest.raises(JournalTransactionNotFoundError):
                    JournalReversalService(session).get_audit_record(
                        self.run_state.run_id, reversal_id
                    )
            else:
                assert_audit(session, self.run_state, original_id, reversal_id)

    @precondition(lambda self: bool(self.run_state.expected.reversals))
    @rule(data=st.data())
    def reject_duplicate(self, data):
        ids = tuple(self.run_state.expected.reversals)
        original_id = data.draw(st.sampled_from(ids), label="previously reversed journal")
        with pytest.raises(JournalAlreadyReversedError):
            reverse_and_record(self.factory, self.run_state, original_id)

    @rule(account=st.sampled_from(tuple(ACCOUNT_KINDS)))
    def query_account(self, account):
        run = self.run_state
        with self.factory() as session:
            service = LedgerBalanceService(session)
            found = service.get_account_balance(run.run_id, run.accounts[account])
            assert found.balance_cents == run.expected.balances()[account]

    @invariant()
    def reconcile_both_runs(self):
        with self.factory() as session:
            for run in self.runs:
                reconcile(session, run)


@pytest.mark.property
def test_stateful_sequences_reconcile_after_each_step(database):
    run_state_machine_as_test(
        lambda: LedgerMachine(database),
        settings=database_settings(current_budget().stateful_examples),
    )


class InjectedFailure(RuntimeError):
    """Test-only exception immediately after the header insert."""


@pytest.mark.parametrize(
    ("boundary", "error", "constraint"),
    [
        ("after_header", InjectedFailure, None),
        ("posting_seal", InvalidJournalPostingError, "journal_transaction_balanced"),
        ("reversal_seal", InvalidJournalPostingError, "journal_reversal_inverse_lines"),
    ],
)
def test_failure_boundaries_preserve_existing_history_and_caller_work(
    database, monkeypatch, boundary, error, constraint
):
    with database() as (factory, engine):
        with factory.begin() as session:
            run = new_run(session, "protected")
        posting = Posting(pair(9700, "1000", "4000"))
        original_id = post_and_record(factory, run, posting)
        with factory() as session:
            before = JournalReversalService(session).get_audit_record(run.run_id, original_id)

        add_entries = JournalRepository.add_entries
        observed_constraints = []

        def capture_constraint(context):
            observed_constraints.append(context.original_exception.diag.constraint_name)

        def corrupt_after_header(repository, entries):
            header = repository.get_transaction(run.run_id, entries[0].transaction_id)
            assert header is not None and not header.sealed
            if boundary == "after_header":
                raise InjectedFailure("synthetic failure after header insert")
            if boundary == "posting_seal":
                entries[0].amount_cents += 1
            else:
                entries[0].account_id = run.accounts["1100"]
            add_entries(repository, entries)

        monkeypatch.setattr(JournalRepository, "add_entries", corrupt_after_header)
        event.listen(engine, "handle_error", capture_constraint)
        try:
            with factory.begin() as session:
                caller_run = new_run(session, "unprotected")
                with pytest.raises(error):
                    if boundary == "reversal_seal":
                        JournalReversalService(session).reverse(run.reversal_request(original_id))
                    else:
                        JournalPostingService(session).post(
                            posting.request(run.run_id, run.accounts)
                        )
                reconcile(session, run)
        finally:
            event.remove(engine, "handle_error", capture_constraint)

        assert observed_constraints == ([] if constraint is None else [constraint])
        with factory() as session:
            assert session.get(BenchmarkRun, caller_run.run_id) is not None
            assert (
                JournalReversalService(session).get_audit_record(run.run_id, original_id) == before
            )
            reconcile(session, run)
            reconcile(session, caller_run)


def test_direct_sql_bigint_overflow_cannot_leave_a_header(database):
    with database() as (factory, _):
        with factory.begin() as session:
            run = new_run(session, "protected")
        post_and_record(factory, run, Posting(pair(MAX_CENTS, "1000", "4000")))
        with factory.begin() as session:
            with pytest.raises(DataError) as rejected, session.begin_nested():
                header = JournalTransaction(
                    run_id=run.run_id,
                    transaction_type="adjustment",
                    description="Synthetic overflow",
                    actor_type="system",
                )
                session.add(header)
                session.flush()
                session.execute(
                    text(
                        "INSERT INTO journal_entries "
                        "(id, run_id, transaction_id, account_id, entry_type, amount_cents, line_number) "
                        "VALUES (:id, :run, :header, :account, 'debit', :amount, 1)"
                    ),
                    dict(
                        id=uuid4(),
                        run=run.run_id,
                        header=header.id,
                        account=run.accounts["1000"],
                        amount=MAX_CENTS + 1,
                    ),
                )
            assert rejected.value.orig.sqlstate == "22003"
        with factory() as session:
            reconcile(session, run)


@pytest.mark.extended
def test_extended_integrity_workload(database):
    start = perf_counter()
    rng = Random(2701)
    posted_count = reversed_count = rejected_count = rollback_count = 0
    codes = tuple(ACCOUNT_KINDS)
    with database() as (factory, _):
        with factory.begin() as session:
            runs = [new_run(session, mode) for mode in MODES * 2]
        for run in runs:
            for batch in range(12):
                committed = []
                with factory.begin() as session:
                    service = JournalPostingService(session)
                    for number in range(20):
                        cents = (
                            BOUNDARIES[number]
                            if number < len(BOUNDARIES)
                            else rng.randint(1, 50_000)
                        )
                        lines = pair(cents, *rng.sample(codes, 2))
                        result = service.post(Posting(lines).request(run.run_id, run.accounts))
                        committed.append((result.transaction.id, lines))
                for journal_id, lines in committed:
                    run.expected.record(journal_id, lines)
                posted_count += len(committed)
                if batch < 10:
                    selected = rng.choice(committed)[0]
                    reversed_id = reverse_and_record(factory, run, selected)
                    with factory() as session:
                        assert_audit(session, run, selected, reversed_id)
                    reversed_count += 1
                if batch < 3:
                    unbalanced = Posting((*pair(20, "1000", "4000"), Line("1000", "debit", 1)))
                    with pytest.raises(UnbalancedJournalTransactionError):
                        post_and_record(factory, run, unbalanced)
                    rejected_count += 1
                if batch < 2:
                    post_and_record(factory, run, Posting(pair(200, "1000", "4000")), rollback=True)
                    rollback_count += 1
        with factory() as session:
            for run in runs:
                reconcile(session, run, individual=True)
    assert (posted_count, reversed_count, rejected_count, rollback_count) == (960, 40, 12, 8)
    print(
        f"Extended ledger workload: {posted_count} postings, {reversed_count} reversals, "
        f"{rejected_count} rejections, {rollback_count} rollbacks, {len(runs)} runs, "
        f"{perf_counter() - start:.2f}s"
    )
