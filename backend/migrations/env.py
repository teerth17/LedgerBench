"""Run LedgerBench migrations using the shared ORM metadata."""

from alembic import context
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from ledgerbench.core.config import load_database_settings
from ledgerbench.db.base import Base
from ledgerbench.db.engine import CONNECT_TIMEOUT_SECONDS, build_database_url
from ledgerbench.execution_trace import models as trace_models  # noqa: F401 - Register execution trace events.
from ledgerbench.idempotency import models as idempotency_models  # noqa: F401 - Register financial idempotency receipts.
from ledgerbench.ledger.accounts import models as account_models  # noqa: F401 - Register LedgerAccount.
from ledgerbench.ledger.journal import models as journal_models  # noqa: F401 - Register journal tables.
from ledgerbench.runs import models  # noqa: F401 - Register BenchmarkRun on Base.metadata.
from ledgerbench.simulator import chargebacks as chargeback_models  # noqa: F401 - Register disputes.
from ledgerbench.simulator import collections as collection_models  # noqa: F401 - Register collection events.
from ledgerbench.simulator import fulfillment as fulfillment_models  # noqa: F401 - Register fulfillment orders.
from ledgerbench.simulator import models as simulator_models  # noqa: F401 - Register simulator tables.
from ledgerbench.simulator import pricing as pricing_models  # noqa: F401 - Register renewal quote pricing.
from ledgerbench.simulator.communications import models as communication_models  # noqa: F401 - Register communications.
from ledgerbench.simulator.invoices import models as invoice_models  # noqa: F401 - Register invoices.
from ledgerbench.simulator.payments import models as payment_models  # noqa: F401 - Register payments.
from ledgerbench.simulator.refunds import models as refund_models  # noqa: F401 - Register refunds.
from ledgerbench.simulator.reviews import models as review_models  # noqa: F401 - Register reviews.


def run_migrations_offline() -> None:
    """Generate PostgreSQL migration SQL without a connection."""
    context.configure(
        dialect_name="postgresql",
        target_metadata=Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Apply migrations through a short-lived, unpooled connection."""
    engine = create_engine(
        build_database_url(load_database_settings()),
        poolclass=NullPool,
        connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS},
        hide_parameters=True,
    )
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=Base.metadata)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
