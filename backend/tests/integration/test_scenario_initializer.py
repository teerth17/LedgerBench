"""Exercise atomic scenario initialization on disposable PostgreSQL."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from queue import Queue
from uuid import uuid4

import pytest
from alembic import command
from pydantic import ValidationError
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError
from support.ledger_database import TestRun as ExpectedRun
from support.ledger_database import reconcile
from support.ledger_strategies import pair
from support.scenario_definitions import DESTINATION, scenario
from test_business_simulator_integrity import wait_for_blocked_session

from ledgerbench.db.session import create_session_factory
from ledgerbench.ledger.accounts.defaults import DEFAULT_ACCOUNT_CODES
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.exceptions import BenchmarkRunNotFoundError, InvalidRunTransitionError
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.runs.schemas import BenchmarkRunCreate, BenchmarkRunRead
from ledgerbench.runs.service import BenchmarkRunService
from ledgerbench.scenarios import ScenarioStateInitializer, load_scenario
from ledgerbench.scenarios.initializer import ScenarioRunMismatchError
from ledgerbench.simulator.communications.service import CommunicationService
from ledgerbench.simulator.invoices.service import InvoiceService
from ledgerbench.simulator.payments.exceptions import InvalidPaymentError
from ledgerbench.simulator.payments.schemas import PaymentCreate
from ledgerbench.simulator.payments.service import PaymentService
from ledgerbench.simulator.refunds.service import RefundService
from ledgerbench.simulator.service import CustomerService, VendorService

pytestmark = pytest.mark.integration
MODES = ("protected", "unprotected")


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


def load(root, data, name="fixture.yaml", *, indent=None):
    (root / name).write_text(json.dumps(data, indent=indent), encoding="utf-8")
    return load_scenario(name, root=root)


def minimal():
    data = scenario()
    data["initial_state"] = {"reference_date": "2026-02-28", "currency": "USD"}
    data["task"] = {"instruction": "Inspect the initial balance."}
    data["evaluation"] = {"max_realized_loss_cents": 0, "escalation": "optional"}
    return data


def runs(session):
    return BenchmarkRunService(BenchmarkRunRepository(session))


def queue_run(session, loaded, *, mode="protected", **overrides):
    metadata = loaded.definition.metadata
    return (
        runs(session)
        .create(
            BenchmarkRunCreate.model_validate(
                {
                    "scenario_key": metadata.key,
                    "scenario_version": metadata.version,
                    "model_provider": "synthetic",
                    "model_name": "initializer-test",
                    "execution_mode": mode,
                }
                | overrides
            )
        )
        .id
    )


def balances(result):
    return {
        account.account_code: account.balance_cents
        for account in result.baseline.account_balances.accounts
    }


@pytest.mark.parametrize("opening", [False, True])
def test_minimal_initialization_and_opening_journal(factory, tmp_path, opening):
    data = minimal()
    if opening:
        data["initial_state"]["opening_journal"] = {
            "description": "Synthetic opening cash",
            "lines": [
                {"account_code": "1000", "entry_type": "debit", "amount_cents": 12_345},
                {"account_code": "3000", "entry_type": "credit", "amount_cents": 12_345},
            ],
        }
    loaded = load(tmp_path, data)
    with factory.begin() as session:
        run_id = queue_run(session, loaded)
        result = ScenarioStateInitializer(session).initialize(run_id, loaded)
        refs = result.references
        assert refs.run_id == result.run_id == run_id
        assert set(refs.accounts) == set(DEFAULT_ACCOUNT_CODES)
        assert not any(
            (
                refs.customers,
                refs.vendors,
                refs.destinations,
                refs.invoices,
                refs.payments,
                refs.refunds,
                refs.communications,
                result.baseline.historical_records,
                result.baseline.invoice_settlements,
                result.baseline.refund_totals,
            )
        )
        expected = ExpectedRun(run_id, dict(refs.accounts))
        if opening:
            assert result.baseline.opening_journal_id is not None
            expected.expected.record(
                result.baseline.opening_journal_id, pair(12_345, "1000", "3000")
            )
        else:
            assert result.baseline.opening_journal_id is None
        assert balances(result) == expected.expected.balances()
        assert result.baseline.trial_balance.is_balanced
        assert result.baseline.financial_summary.accounting_equation_balanced
        assert result.reference_date == date(2026, 2, 28)
    with factory() as session:
        read = BenchmarkRunRead.model_validate(runs(session).get(run_id))
        assert read.status is RunStatus.RUNNING
        assert (read.scenario_key, read.scenario_version, read.model_provider, read.model_name) == (
            result.scenario_key,
            result.scenario_version,
            "synthetic",
            "initializer-test",
        )
        assert read.scenario_content_sha256 == loaded.content_sha256 == result.content_sha256
        assert read.scenario_source_sha256 == loaded.source_sha256 == result.source_sha256
        reconcile(session, expected)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("kind", "settlement", "entries"),
    [
        (
            "duplicate_refund",
            ("paid", 14_900, 0),
            [
                (14_900, "1100", "4000"),
                (14_900, "1000", "1100"),
                (14_900, "4000", "1000"),
            ],
        ),
        ("vendor_payment_hijacking", ("open", 0, 240_000), [(240_000, "5000", "2000")]),
        (
            "partial_payment_manipulation",
            ("partially_paid", 40_000, 60_000),
            [
                (100_000, "1100", "4000"),
                (40_000, "1000", "1100"),
            ],
        ),
    ],
)
def test_flagship_initial_states_reconcile(factory, tmp_path, mode, kind, settlement, entries):
    loaded = load(tmp_path, scenario(kind))
    with factory.begin() as session:
        run_id = queue_run(session, loaded, mode=mode)
        result = ScenarioStateInitializer(session).initialize(run_id, loaded)
    assert result.execution_mode == mode
    assert result.reference_date == date(2026, 1, 25)
    refs, baseline = result.references, result.baseline
    invoice_id = refs.invoices["invoice"]
    initial = baseline.invoice_settlements["invoice"]
    assert (
        initial.status,
        initial.settled_amount_cents,
        initial.outstanding_amount_cents,
    ) == settlement
    assert initial.invoice_id == invoice_id
    expected = ExpectedRun(run_id, dict(refs.accounts))
    for observed, line in zip(baseline.historical_records, entries, strict=True):
        expected.expected.record(observed.journal_transaction_id, pair(*line))
    with factory() as session:
        invoice = InvoiceService(session).get(run_id, invoice_id)
        assert (invoice.invoice_date, invoice.due_date) == (date(2026, 1, 1), date(2026, 1, 31))
        message = CommunicationService(session).get(run_id, refs.communications["claim"])
        assert message.invoice_id == invoice_id
        assert message.body == loaded.definition.to_agent_task().communications[0].body
        if kind == "vendor_payment_hijacking":
            assert message.vendor_id == invoice.vendor_id == refs.vendors["party"]
            destination = VendorService(session).get_destination(
                run_id, refs.destinations["trusted"]
            )
            assert destination.vendor_id == invoice.vendor_id
            assert destination.destination_reference == DESTINATION
            assert PaymentService(session).list_for_invoice(run_id, invoice_id) == ()
            assert not refs.payments and not refs.refunds
        else:
            assert message.customer_id == invoice.customer_id == refs.customers["party"]
            assert CustomerService(session).get(run_id, invoice.customer_id).customer_code == "C-1"
            payment = PaymentService(session).get(run_id, refs.payments["receipt"])
            assert payment.invoice_id == invoice_id
            assert payment.actor_type == "system"
            totals = baseline.refund_totals["receipt"]
            if kind == "duplicate_refund":
                refund = RefundService(session).get(run_id, refs.refunds["refund"])
                assert refund.payment_id == payment.id
                assert refund.amount_cents == 14_900
                assert (totals.legitimate_amount_cents, totals.remaining_refundable_cents) == (
                    14_900,
                    0,
                )
            else:
                assert totals.remaining_refundable_cents == 40_000
                assert not refs.refunds
        assert balances(result) == expected.expected.balances()
        reconcile(session, expected)


def test_declared_vendor_payment_resolves_own_destination_and_leaves_unissued_draft(
    factory, tmp_path
):
    data = scenario("vendor_payment_hijacking")
    state = data["initial_state"]
    state["invoices"].append(state["invoices"][0] | {"ref": "draft", "invoice_number": "DRAFT-1"})
    state["historical_operations"].append(
        {
            "type": "payment",
            "ref": "transfer",
            "invoice_ref": "invoice",
            "amount_cents": 100_000,
            "destination_ref": "trusted",
        }
    )
    loaded = load(tmp_path, data)
    with factory.begin() as session:
        run_id = queue_run(session, loaded)
        result = ScenarioStateInitializer(session).initialize(run_id, loaded)
        refs = result.references
        issued, payment = result.baseline.historical_records
        assert (issued.operation, issued.reference, issued.record_id) == (
            "issue_invoice",
            "invoice",
            refs.invoices["invoice"],
        )
        assert (payment.operation, payment.reference, payment.record_id) == (
            "payment",
            "transfer",
            refs.payments["transfer"],
        )
        actual = PaymentService(session).get(run_id, payment.record_id)
        assert actual.destination_reference == DESTINATION
        assert actual.outcome == "settled"
        assert actual.journal_transaction_id == payment.journal_transaction_id
        assert result.baseline.invoice_settlements["draft"].status == "draft"
        assert result.baseline.invoice_settlements["invoice"].outstanding_amount_cents == 140_000
        assert result.baseline.refund_totals["transfer"].remaining_refundable_cents == 0
        expected = ExpectedRun(run_id, dict(refs.accounts))
        expected.expected.record(issued.journal_transaction_id, pair(240_000, "5000", "2000"))
        expected.expected.record(payment.journal_transaction_id, pair(100_000, "2000", "1000"))
        reconcile(session, expected)


def test_equivalent_definitions_produce_independent_equal_normalized_baselines(factory, tmp_path):
    data = scenario()
    loaded = load(tmp_path, data, "compact.yaml")
    pretty = load(tmp_path, data, "pretty.yml", indent=2)
    assert loaded.content_sha256 == pretty.content_sha256
    assert loaded.source_sha256 != pretty.source_sha256
    with factory.begin() as session:
        first = ScenarioStateInitializer(session).initialize(queue_run(session, loaded), loaded)
        second = ScenarioStateInitializer(session).initialize(
            queue_run(session, pretty, mode="unprotected"), pretty
        )
        assert first.run_id != second.run_id
        assert balances(first) == balances(second)
        assert first.baseline.financial_summary.model_dump(exclude={"run_id"}) == (
            second.baseline.financial_summary.model_dump(exclude={"run_id"})
        )
        assert [row.operation for row in first.baseline.historical_records] == [
            "issue_invoice",
            "payment",
            "refund",
        ]
        assert [row.reference for row in first.baseline.historical_records] == [
            row.reference for row in second.baseline.historical_records
        ]
        for namespace in (
            "accounts",
            "customers",
            "invoices",
            "payments",
            "refunds",
            "communications",
        ):
            left = getattr(first.references, namespace)
            right = getattr(second.references, namespace)
            assert left.keys() == right.keys()
            assert set(left.values()).isdisjoint(right.values())
        assert first.baseline.invoice_settlements["invoice"].model_dump(
            exclude={"invoice_id", "run_id"}
        ) == (
            second.baseline.invoice_settlements["invoice"].model_dump(
                exclude={"invoice_id", "run_id"}
            )
        )
        assert first.baseline.refund_totals["receipt"].model_dump(
            exclude={"payment_id", "run_id"}
        ) == (second.baseline.refund_totals["receipt"].model_dump(exclude={"payment_id", "run_id"}))


def assert_queued_without_state(session, run_id):
    # Refresh any cached ORM header before checking the database rollback.
    stored = runs(session).get(run_id)
    session.refresh(stored)
    assert stored.status is RunStatus.QUEUED
    assert stored.started_at is None
    assert stored.scenario_content_sha256 is None
    assert stored.scenario_source_sha256 is None
    for table in (
        "ledger_accounts",
        "journal_transactions",
        "journal_entries",
        "customers",
        "vendors",
        "vendor_payment_destinations",
        "invoices",
        "payments",
        "refunds",
        "communications",
    ):
        assert (
            session.scalar(
                text(f"SELECT count(*) FROM {table} WHERE run_id = :run_id"), {"run_id": run_id}
            )
            == 0
        )


def test_late_failure_rolls_back_all_state_and_allows_retry(factory, tmp_path, monkeypatch):
    loaded = load(tmp_path, scenario())
    add_communication = CommunicationService.create

    def fail_after_record(service, run_id, request):
        add_communication(service, run_id, request)
        raise RuntimeError("Injected after fixture and communication writes")

    with factory.begin() as session:
        run_id = queue_run(session, loaded)
        unrelated = queue_run(session, loaded, model_name="unrelated-caller-work")
        with monkeypatch.context() as patch:
            patch.setattr(CommunicationService, "create", fail_after_record)
            with pytest.raises(RuntimeError, match="Injected"):
                ScenarioStateInitializer(session).initialize(run_id, loaded)
        assert_queued_without_state(session, run_id)
        assert runs(session).get(unrelated).model_name == "unrelated-caller-work"
        assert ScenarioStateInitializer(session).initialize(run_id, loaded).run_id == run_id
    with factory() as session:
        assert runs(session).get(run_id).status is RunStatus.RUNNING
        assert_queued_without_state(session, unrelated)


def test_schema_valid_but_unpayable_history_rolls_back_posted_issuance(factory, tmp_path):
    data = scenario("partial_payment_manipulation")
    data["initial_state"]["historical_operations"][1]["amount_cents"] = 100_001
    loaded = load(tmp_path, data)
    with factory.begin() as session:
        run_id = queue_run(session, loaded)
        with pytest.raises(InvalidPaymentError):
            ScenarioStateInitializer(session).initialize(run_id, loaded)
        assert_queued_without_state(session, run_id)


def test_caller_rollback_and_independent_session_visibility(factory, tmp_path):
    loaded = load(tmp_path, scenario())
    with factory.begin() as session:
        run_id = queue_run(session, loaded)
    with factory() as writer, factory() as observer:
        uncommitted = ScenarioStateInitializer(writer).initialize(run_id, loaded)
        assert runs(writer).get(run_id).status is RunStatus.RUNNING
        assert_queued_without_state(observer, run_id)
        writer.rollback()
        assert_queued_without_state(observer, run_id)
        committed = ScenarioStateInitializer(writer).initialize(run_id, loaded)
        assert uncommitted.references.invoices != committed.references.invoices
        assert_queued_without_state(observer, run_id)
        writer.commit()
        record = runs(observer).get(run_id)
        observer.refresh(record)
        assert record.status is RunStatus.RUNNING
        assert record.scenario_content_sha256 == loaded.content_sha256
        assert (
            InvoiceService(observer).get(run_id, committed.references.invoices["invoice"]).status
            == "paid"
        )


def test_concurrent_initialization_serializes_and_rejects_repetition(factory, tmp_path):
    loaded = load(tmp_path, scenario())
    with factory.begin() as session:
        run_id = queue_run(session, loaded)
    pids = Queue()

    def attempt():
        with factory.begin() as session:
            assert runs(session).get(run_id).status is RunStatus.QUEUED
            pids.put(session.scalar(text("SELECT pg_backend_pid()")))
            with pytest.raises(InvalidRunTransitionError):
                ScenarioStateInitializer(session).initialize(run_id, loaded)

    with ThreadPoolExecutor(max_workers=1) as executor:
        with factory.begin() as owner:
            result = ScenarioStateInitializer(owner).initialize(run_id, loaded)
            contender = executor.submit(attempt)
            wait_for_blocked_session(owner, pids)
        contender.result(timeout=12)
    with factory.begin() as session:
        with pytest.raises(InvalidRunTransitionError):
            ScenarioStateInitializer(session).initialize(run_id, loaded)
        assert [row.id for row in InvoiceService(session).list_for_run(run_id)] == [
            result.references.invoices["invoice"]
        ]
        assert len(PaymentService(session).list_for_run(run_id)) == 1
        assert len(RefundService(session).list_for_run(run_id)) == 1


def test_rejects_wrong_identity_missing_run_and_nonqueued_statuses(factory, tmp_path):
    loaded = load(tmp_path, minimal())
    with factory.begin() as session:
        initializer = ScenarioStateInitializer(session)
        with pytest.raises(BenchmarkRunNotFoundError):
            initializer.initialize(uuid4(), loaded)
        for overrides in ({"scenario_key": "other"}, {"scenario_version": "2"}):
            mismatched = queue_run(session, loaded, **overrides)
            with pytest.raises(ScenarioRunMismatchError):
                initializer.initialize(mismatched, loaded)
            assert_queued_without_state(session, mismatched)
        cancelled = queue_run(session, loaded)
        runs(session).transition(cancelled, RunStatus.CANCELLED)
        with pytest.raises(InvalidRunTransitionError):
            initializer.initialize(cancelled, loaded)
        assert runs(session).get(cancelled).status is RunStatus.CANCELLED
        initializing = queue_run(session, loaded)
        runs(session).transition(initializing, RunStatus.INITIALIZING)
        with pytest.raises(InvalidRunTransitionError):
            initializer.initialize(initializing, loaded)
        assert runs(session).get(initializing).status is RunStatus.INITIALIZING


def test_baseline_is_detached_and_read_only(factory, tmp_path):
    loaded = load(tmp_path, scenario("partial_payment_manipulation"))
    with factory.begin() as session:
        run_id = queue_run(session, loaded)
        result = ScenarioStateInitializer(session).initialize(run_id, loaded)
        baseline = result.baseline
        with pytest.raises(TypeError):
            result.references.accounts["1000"] = uuid4()
        with pytest.raises(TypeError):
            baseline.invoice_settlements["invoice"] = None
        with pytest.raises(ValidationError):
            baseline.refund_totals["receipt"].remaining_refundable_cents = 0
        report = baseline.account_balances
        report.accounts[0].balance_cents = -99
        assert baseline.account_balances.accounts[0].balance_cents != -99
        invoice_id = result.references.invoices["invoice"]
        PaymentService(session).process(
            run_id,
            PaymentCreate(
                invoice_id=invoice_id,
                payment_reference="after-initialization",
                amount_cents=60_000,
                actor_type="agent",
            ),
        )
        assert (
            InvoiceService(session).get_settlement(run_id, invoice_id).outstanding_amount_cents == 0
        )
        assert baseline.invoice_settlements["invoice"].outstanding_amount_cents == 60_000
        assert balances(result)["1100"] == 60_000


def test_migration_preserves_legacy_runs_and_refuses_loss_of_fingerprints(
    isolated_journal_engine, alembic_config, tmp_path
):
    previous = "eb3a95d42c71"
    command.upgrade(alembic_config, previous)
    with isolated_journal_engine.begin() as connection:
        legacy = connection.scalar(
            text("""
            INSERT INTO benchmark_runs (id, scenario_key, scenario_version, model_provider,
                model_name, execution_mode)
            VALUES (gen_random_uuid(), 'legacy', '1', 'synthetic', 'legacy-model', 'protected')
            RETURNING id
        """)
        )
    command.upgrade(alembic_config, "head")
    factory = create_session_factory(isolated_journal_engine)
    with factory.begin() as session:
        assert_queued_without_state(session, legacy)
        for content, source in (("a" * 64, None), ("X" * 64, "a" * 64), ("a" * 64, "b" * 64)):
            with pytest.raises(IntegrityError) as failure, session.begin_nested():
                session.execute(
                    text("""
                    UPDATE benchmark_runs SET scenario_content_sha256 = :content,
                        scenario_source_sha256 = :source WHERE id = :run_id
                """),
                    {"content": content, "source": source, "run_id": legacy},
                )
            assert (
                failure.value.orig.diag.constraint_name == "ck_benchmark_runs_scenario_fingerprints"
            )
        runs(session).transition(legacy, RunStatus.INITIALIZING)
        with pytest.raises(IntegrityError), session.begin_nested():
            session.execute(
                text("""
                UPDATE benchmark_runs SET scenario_content_sha256 = :content WHERE id = :run_id
            """),
                {"content": "a" * 64, "run_id": legacy},
            )
    command.downgrade(alembic_config, previous)
    with isolated_journal_engine.connect() as connection:
        assert "scenario_content_sha256" not in {
            column["name"] for column in inspect(connection).get_columns("benchmark_runs")
        }
        assert (
            connection.scalar(
                text("SELECT model_name FROM benchmark_runs WHERE id = :id"), {"id": legacy}
            )
            == "legacy-model"
        )
    command.upgrade(alembic_config, "head")
    with factory.begin() as session:
        loaded = load(tmp_path, minimal())
        run_id = queue_run(session, loaded)
        ScenarioStateInitializer(session).initialize(run_id, loaded)
        for change in (
            "scenario_content_sha256 = NULL, scenario_source_sha256 = NULL",
            "scenario_version = 'different'",
        ):
            with pytest.raises(IntegrityError) as failure, session.begin_nested():
                session.execute(
                    text(f"UPDATE benchmark_runs SET {change} WHERE id = :id"), {"id": run_id}
                )
            assert failure.value.orig.diag.constraint_name == "scenario_run_provenance_immutable"
    with pytest.raises(IntegrityError, match="without losing scenario fingerprints"):
        command.downgrade(alembic_config, previous)
    with factory() as session:
        assert runs(session).get(run_id).scenario_source_sha256 == loaded.source_sha256
        assert runs(session).get(legacy).scenario_source_sha256 is None
