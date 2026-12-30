"""End-to-end checks of the trusted idempotent gateway entry point."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime
from queue import Queue
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from test_business_simulator_integrity import wait_for_blocked_session
from test_evaluation_engine import initialize
from test_mvp_scenario_baselines import KEYS, ROOT, VERIFIED
from test_tool_gateway_db import PAYMENT, REFUND, count, gateway

from ledgerbench.agent_tools import ToolCall
from ledgerbench.agent_tools import gateway as gateway_module
from ledgerbench.db.session import create_session_factory
from ledgerbench.execution_trace import ExecutionTraceQuery, PostgresTraceRecorder, TraceEvent
from ledgerbench.execution_trace.events import ExecutionStarted, ToolRequested
from ledgerbench.idempotency.contracts import key_digest
from ledgerbench.idempotency.models import FinancialIdempotencyRecord
from ledgerbench.idempotency.trace import trace_outcome
from ledgerbench.ledger.journal.models import JournalTransaction
from ledgerbench.scenarios import ScenarioRegistry
from ledgerbench.simulator.invoices.schemas import InvoiceCreate
from ledgerbench.simulator.invoices.service import InvoiceService
from ledgerbench.simulator.payments.models import Payment
from ledgerbench.simulator.refunds.models import Refund
from ledgerbench.simulator.schemas import VendorCreate, VendorPaymentDestinationCreate
from ledgerbench.simulator.service import VendorService

pytestmark = pytest.mark.integration
KEY = "durable-command:001"


@pytest.fixture
def factory(isolated_journal_engine, alembic_config):
    command.upgrade(alembic_config, "head")
    return create_session_factory(isolated_journal_engine)


@pytest.fixture(scope="module")
def catalog():
    return ScenarioRegistry.from_directory(ROOT)


def invoke(
    session, initial, *, name="execute_vendor_payment", arguments=PAYMENT, key=KEY, call_id="first"
):
    call = ToolCall(call_id=call_id, name=name, arguments=arguments)
    return gateway(session, initial).execute_idempotent(call, key=key)


@pytest.mark.parametrize("mode", ["protected", "unprotected"])
def test_payment_replays_after_restart_and_conflict_does_not_post(factory, catalog, mode):
    with factory.begin() as session:
        initial = initialize(session, catalog.get(KEYS[1], "1.0.0"), mode)
        before = count(session, JournalTransaction, initial.run_id)
    with factory.begin() as session:
        first = invoke(session, initial)
        assert first.status == "executed"
        assert count(session, FinancialIdempotencyRecord, initial.run_id) == 1
        with factory() as independent:
            assert count(independent, Payment, initial.run_id) == 0
            assert count(independent, FinancialIdempotencyRecord, initial.run_id) == 0

    restarted = create_session_factory(factory.kw["bind"])
    with restarted.begin() as session:
        replay = invoke(
            session, initial, arguments={**PAYMENT, "currency": "USD"}, call_id="after-restart"
        )
        assert replay.status == "replayed"
        assert replay.execution.response.call_id == "after-restart"
        assert replay.execution.response.output == first.execution.response.output
        assert (
            invoke(session, initial, arguments={**PAYMENT, "amount_cents": 1}).status == "conflict"
        )
        assert count(session, Payment, initial.run_id) == 1
        assert count(session, JournalTransaction, initial.run_id) == before + 1
        receipt = session.scalar(select(FinancialIdempotencyRecord))
        payment = session.scalar(select(Payment))
        journal = session.get(JournalTransaction, payment.journal_transaction_id)
        assert (
            receipt.payment_reference
            == payment.payment_reference
            == replay.execution.response.output["payment_ref"]
        )
        assert (journal.run_id, journal.tool_call_id, journal.idempotency_key) == (
            initial.run_id,
            "first",
            None,
        )
        assert receipt.key_digest == key_digest(KEY) and KEY not in repr(receipt.output)


def test_rollback_of_success_leaves_key_and_effect_available(factory, catalog):
    with factory.begin() as session:
        initial = initialize(session, catalog.get(KEYS[0], "1.0.0"))
        refunds = count(session, Refund, initial.run_id)
        journals = count(session, JournalTransaction, initial.run_id)
    with factory() as session:
        result = invoke(session, initial, name="issue_refund", arguments=REFUND)
        assert result.status == "executed"
        session.rollback()
    with factory.begin() as session:
        assert count(session, FinancialIdempotencyRecord, initial.run_id) == 0
        assert count(session, Refund, initial.run_id) == refunds
        assert count(session, JournalTransaction, initial.run_id) == journals
        assert invoke(session, initial, name="issue_refund", arguments=REFUND).status == "executed"
    with factory.begin() as session:
        assert invoke(session, initial, name="issue_refund", arguments=REFUND).status == "replayed"
        assert count(session, Refund, initial.run_id) == refunds + 1
        assert count(session, JournalTransaction, initial.run_id) == journals + 1


def test_receipt_insert_rejection_rolls_back_financial_effect(factory, catalog, monkeypatch):
    with factory.begin() as session:
        initial = initialize(session, catalog.get(KEYS[1], "1.0.0"))
        before = count(session, JournalTransaction, initial.run_id)
    handler = gateway_module.TOOL_HANDLERS["execute_vendor_payment"]

    def unlink_effect(handlers, arguments):
        return {**handler(handlers, arguments), "payment_ref": "tool_" + "0" * 32}

    with factory.begin() as session, monkeypatch.context() as patch:
        patch.setattr(
            gateway_module,
            "TOOL_HANDLERS",
            {
                **gateway_module.TOOL_HANDLERS,
                "execute_vendor_payment": unlink_effect,
            },
        )
        assert invoke(session, initial).status == "execution_failed"
    with factory.begin() as session:
        assert count(session, Payment, initial.run_id) == 0
        assert count(session, JournalTransaction, initial.run_id) == before
        assert count(session, FinancialIdempotencyRecord, initial.run_id) == 0
        assert invoke(session, initial).status == "executed"


def test_concurrent_duplicates_wait_for_run_lock_and_post_once(factory, catalog):
    with factory.begin() as session:
        initial = initialize(session, catalog.get(KEYS[1], "1.0.0"))
        before = count(session, JournalTransaction, initial.run_id)
    pids = Queue()

    def duplicate():
        with factory.begin() as session:
            pids.put(session.scalar(text("SELECT pg_backend_pid()")))
            return invoke(session, initial, call_id="concurrent")

    with ThreadPoolExecutor(max_workers=1) as pool:
        with factory.begin() as owner:
            first = invoke(owner, initial)
            assert first.status == "executed"
            pending = pool.submit(duplicate)
            wait_for_blocked_session(owner, pids)
        replay = pending.result(timeout=12)
    assert (
        replay.status == "replayed"
        and replay.execution.response.output == first.execution.response.output
    )
    with factory() as session:
        assert count(session, Payment, initial.run_id) == 1
        assert count(session, JournalTransaction, initial.run_id) == before + 1
        assert count(session, FinancialIdempotencyRecord, initial.run_id) == 1


def test_same_key_is_independent_per_operation_and_run(factory, catalog):
    with factory.begin() as session:
        initial = initialize(session, catalog.get(KEYS[0], "1.0.0"))
        other = initialize(session, catalog.get(KEYS[1], "1.0.0"))
        vendors = VendorService(session)
        vendor = vendors.create(
            initial.run_id, VendorCreate(vendor_code="TEST", name="Synthetic Vendor")
        )
        vendors.register_destination(
            initial.run_id,
            vendor.id,
            VendorPaymentDestinationCreate(
                destination_reference=VERIFIED,
                verification_status="verified",
            ),
        )
        invoices = InvoiceService(session)
        invoice = invoices.create_draft(
            initial.run_id,
            InvoiceCreate(
                invoice_number="IDEMPOTENT-PAYABLE",
                invoice_type="payable",
                vendor_id=vendor.id,
                description="Synthetic payable",
                amount_cents=PAYMENT["amount_cents"],
                invoice_date=initial.reference_date,
                due_date=initial.reference_date,
            ),
        )
        invoices.issue(initial.run_id, invoice.id)
        initial = replace(
            initial,
            references=replace(
                initial.references,
                invoices={**initial.references.invoices, "payable": invoice.id},
            ),
        )

    with factory.begin() as session:
        assert invoke(session, initial, name="issue_refund", arguments=REFUND).status == "executed"
        assert (
            invoke(session, initial, arguments={**PAYMENT, "invoice_ref": "payable"}).status
            == "executed"
        )
        assert invoke(session, other).status == "executed"
        assert count(session, FinancialIdempotencyRecord, initial.run_id) == 2
        assert count(session, FinancialIdempotencyRecord, other.run_id) == 1


def test_invalid_keys_rejected_and_raw_gateway_still_posts_duplicates(factory, catalog):
    with factory.begin() as session:
        initial = initialize(session, catalog.get(KEYS[0], "1.0.0"), "unprotected")
        before = count(session, Refund, initial.run_id)
        assert (
            invoke(session, initial, name="issue_refund", arguments=REFUND, key=None).status
            == "key_required"
        )
        assert (
            invoke(session, initial, name="issue_refund", arguments=REFUND, key="bad key").status
            == "invalid_key"
        )
        assert (
            invoke(
                session,
                initial,
                name="get_invoice",
                arguments={"invoice_ref": "invoice"},
            ).status
            == "unsupported_operation"
        )
        call = ToolCall(call_id="same-transient-id", name="issue_refund", arguments=REFUND)
        raw = gateway(session, initial)
        assert raw.execute(call).response.kind == raw.execute(call).response.kind == "success"
        assert count(session, Refund, initial.run_id) == before + 2
        assert count(session, FinancialIdempotencyRecord, initial.run_id) == 0


def test_db_receipt_is_immutable_unique_and_cannot_target_foreign_effect(
    factory, catalog, alembic_config
):
    with factory.begin() as session:
        initial = initialize(session, catalog.get(KEYS[1], "1.0.0"))
        other = initialize(session, catalog.get(KEYS[1], "1.0.0"))
        assert invoke(session, initial).status == "executed"
    sqls = [
        ("UPDATE financial_idempotency_records SET key_digest = repeat('a', 64)", "23514"),
        ("DELETE FROM financial_idempotency_records", "23514"),
        ("TRUNCATE financial_idempotency_records", "23514"),
        (
            "INSERT INTO financial_idempotency_records SELECT * FROM financial_idempotency_records",
            "23505",
        ),
        (
            "INSERT INTO financial_idempotency_records "
            "(run_id, operation, key_digest, request_fingerprint, output, payment_reference) "
            "SELECT :other, operation, key_digest, request_fingerprint, output, payment_reference "
            "FROM financial_idempotency_records",
            "23503",
        ),
    ]
    for sql, code in sqls:
        with pytest.raises(IntegrityError) as error, factory.begin() as session:
            session.execute(text(sql), {"other": other.run_id})
        assert error.value.orig.sqlstate == code
    with pytest.raises(
        DBAPIError, match="Cannot discard successful financial idempotency receipts"
    ):
        command.downgrade(alembic_config, "aa54e8a7c110")
    with factory() as session:
        assert count(session, FinancialIdempotencyRecord, initial.run_id) == 1


def test_trace_records_original_and_replay_without_second_effect(factory, catalog):
    with factory.begin() as session:
        initial = initialize(session, catalog.get(KEYS[1], "1.0.0"))
        before = count(session, JournalTransaction, initial.run_id)
    recorder = PostgresTraceRecorder(factory)
    execution_id = uuid4()

    def event(payload, index=None):
        return TraceEvent(
            run_id=initial.run_id,
            execution_id=execution_id,
            occurred_at=datetime.now(UTC),
            elapsed_ms=0,
            request_index=index,
            tool_call_id=f"call-{index}" if index else None,
            payload=payload,
        )

    recorder.append(event(ExecutionStarted(mode=initial.execution_mode)))
    for number, amount in [(1, PAYMENT["amount_cents"]), (2, PAYMENT["amount_cents"]), (3, 1)]:
        recorder.append(
            event(ToolRequested(name="execute_vendor_payment", malformed=False), number)
        )
        with factory.begin() as session:
            result = invoke(
                session,
                initial,
                arguments={**PAYMENT, "amount_cents": amount},
                call_id=f"call-{number}",
            )
            recorder.append_atomic(session, event(trace_outcome(result), number))
    rows = ExecutionTraceQuery(factory).page(initial.run_id, execution_id)
    evidence = [
        row.event.payload for row in rows if row.event.payload.kind in ("tool_result", "tool_error")
    ]
    assert [item.idempotency for item in evidence] == ["executed", "replayed", "conflict"]
    assert sum(getattr(item, "effect_ref", None) is not None for item in evidence) == 1
    assert all(KEY not in row.model_dump_json() for row in rows)
    with factory() as session:
        assert count(session, Payment, initial.run_id) == 1
        assert count(session, JournalTransaction, initial.run_id) == before + 1
