"""Reconcile concurrent posting on shared and independent benchmark runs."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from alembic import command
from sqlalchemy import text
from support.ledger_database import new_run, reconcile
from support.ledger_strategies import MAX_CENTS, MODES, Posting, pair

from ledgerbench.db.session import create_session_factory
from ledgerbench.ledger.journal.service import JournalPostingService

pytestmark = pytest.mark.integration
WORKERS = 4


@pytest.mark.parametrize("run_count", [1, 2], ids=["shared-run", "independent-runs"])
def test_concurrent_journal_posting_reconciles(run_count, isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    factory = create_session_factory(isolated_journal_engine)
    with factory.begin() as session:
        runs = [new_run(session, mode) for mode in MODES[:run_count]]
    barrier = Barrier(WORKERS, timeout=8)

    def post_batch(worker, run):
        results = []
        with factory.begin() as session:
            session.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait()
            service = JournalPostingService(session)
            for cents in (MAX_CENTS - worker, 1 + worker, 9700 + worker, 2**31 + worker):
                lines = pair(cents, "1000", "3000" if worker % 2 else "4000")
                result = service.post(Posting(lines).request(run.run_id, run.accounts))
                results.append((result.transaction.id, lines))
        return results

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        assigned = [runs[worker % run_count] for worker in range(WORKERS)]
        futures = [pool.submit(post_batch, worker, run) for worker, run in enumerate(assigned)]
        for run, future in zip(assigned, futures, strict=True):
            for transaction_id, lines in future.result(timeout=25):
                run.expected.record(transaction_id, lines)

    with factory() as session:
        assert sum(len(run.expected.transactions) for run in runs) == 16
        for run in runs:
            reconcile(session, run, individual=True)
