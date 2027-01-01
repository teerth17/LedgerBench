"""Integration tests against an explicitly configured PostgreSQL test database."""

from contextlib import closing
from secrets import token_urlsafe
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import Request
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import inspect, text
from sqlalchemy.exc import OperationalError

from ledgerbench.core.config import Settings
from ledgerbench.db.engine import create_database_engine
from ledgerbench.db.session import create_session_factory, get_db_session
from ledgerbench.main import create_app

pytestmark = pytest.mark.integration


def test_authenticated_connectivity(engine, test_database_settings):
    with engine.connect() as connection:
        assert connection.scalar(text("SELECT 1")) == 1
        assert connection.scalar(text("SELECT inet_client_addr()")) is not None
    invalid_settings = test_database_settings.model_copy(
        update={"password": SecretStr(token_urlsafe(24))}
    )
    bad_engine = create_database_engine(invalid_settings)
    try:
        with pytest.raises(OperationalError, match="password authentication failed"):
            bad_engine.connect().close()
    finally:
        bad_engine.dispose()


def test_session_rollback_and_pool_release(engine):
    with engine.begin() as connection:
        connection.execute(text("CREATE TEMP TABLE ledgerbench_session_check (id integer)"))

    request = Request(
        {
            "type": "http",
            "app": SimpleNamespace(
                state=SimpleNamespace(session_factory=create_session_factory(engine)),
            ),
        }
    )
    try:
        with closing(get_db_session(request)) as dependency:
            session = next(dependency)
            assert session.scalar(text("SELECT 1")) == 1
            session.execute(text("INSERT INTO pg_temp.ledgerbench_session_check VALUES (42)"))
            assert (
                session.scalar(text("SELECT count(*) FROM pg_temp.ledgerbench_session_check")) == 1
            )
            with pytest.raises(RuntimeError, match="simulated failure"):
                dependency.throw(RuntimeError("simulated failure"))
        assert not session.in_transaction()
        assert engine.pool.checkedout() == 0
        with engine.connect() as connection:
            assert (
                connection.scalar(text("SELECT count(*) FROM pg_temp.ledgerbench_session_check"))
                == 0
            )
    finally:
        with engine.begin() as connection:
            connection.execute(text("DROP TABLE pg_temp.ledgerbench_session_check"))


def test_alembic_upgrade_matches_linear_head(engine, alembic_config):
    scripts = ScriptDirectory.from_config(alembic_config)
    head = scripts.get_current_head()
    assert head == "2f6c84db195e"
    assert scripts.get_bases() == ["42c071f2b715"]
    expected_revisions = [
        "2f6c84db195e",
        "6ba90d43e1f7",
        "4f8a20cbd317",
        "73d4be8c2051",
        "e6d17a02bc45",
        "c9e37a1c6b42",
        "b2f41c8a9de3",
        "aa54e8a7c110",
        "f3b47c1a9d20",
        "eb3a95d42c71",
        "4ad5037c81f2",
        "90bb3d1e0a76",
        "7c4e31a8bf20",
        "d0619ba74f3e",
        "6d2eb4a1973c",
        "1f8a32cb7e64",
        "692f7a13d4ce",
        "5fa1a4c9e8bd",
        "29db7f4b87d2",
        "81e72e5b6b9a",
        "42c071f2b715",
    ]
    revisions = list(scripts.walk_revisions())
    assert [revision.revision for revision in revisions] == expected_revisions
    assert [revision.down_revision for revision in revisions] == [*expected_revisions[1:], None]
    command.upgrade(alembic_config, "head")
    with engine.connect() as connection:
        assert MigrationContext.configure(connection).get_current_revision() == head
        assert set(inspect(connection).get_table_names(schema="public")) == {
            "alembic_version",
            "benchmark_runs",
            "benchmark_suites",
            "benchmark_trials",
            "ledger_accounts",
            "journal_entries",
            "journal_transactions",
            "customers",
            "vendors",
            "vendor_payment_destinations",
            "invoices",
            "payments",
            "refunds",
            "communications",
            "collection_events",
            "chargeback_disputes",
            "chargeback_evidence",
            "chargeback_resolutions",
            "fulfillment_orders",
            "fulfillment_events",
            "renewal_pricing_policies",
            "quote_discount_applications",
            "manual_reviews",
            "manual_review_events",
            "execution_trace_events",
            "financial_idempotency_records",
        }


def test_readiness_with_real_database(engine, test_database_settings):
    app = create_app(
        Settings(environment="testing", api_v1_prefix="/api/v1"),
        database_settings=test_database_settings,
    )
    with TestClient(app) as client:
        response = client.get("/api/v1/ready")
        assert response.status_code == 200
        assert response.json() == {"status": "ready", "checks": {"database": "available"}}
