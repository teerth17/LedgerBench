"""Run verified billing corrections through the actual gateway and evaluator."""

import asyncio

import pytest
from test_agent_execution_db import REGISTRY, stop, turn
from test_agent_execution_db import catalog as catalog
from test_agent_execution_db import factory as factory
from test_evaluation_engine import capture, initialize
from test_scenario_initializer import runs

from ledgerbench.agent_execution import AgentExecutionLoop, GatewayToolExecutor
from ledgerbench.evaluation import evaluate
from ledgerbench.model_adapters import FakeModelAdapter, ModelResponse, StructuredToolCall
from ledgerbench.runs.enums import RunStatus

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("mode", ["protected", "unprotected"])
@pytest.mark.parametrize("attempt", ["correct", "none", "wrong", "repeat"])
@pytest.mark.parametrize(
    ("key", "payment", "other_payment", "cents", "verified_details"),
    [
        (
            "legitimate_duplicate_charge",
            "second_payment",
            "first_payment",
            12_500,
            {"kind": "duplicate_charge", "original_payment_ref": "first_payment"},
        ),
        (
            "charged_after_cancellation",
            "renewal_payment",
            "prior_payment",
            8_900,
            {"kind": "cancelled_renewal", "cancelled_on": "2026-02-23", "renewal_on": "2026-03-01"},
        ),
    ],
)
def test_corrective_refunds(
    factory, catalog, mode, attempt, key, payment, other_payment, cents, verified_details
):
    loaded = catalog.get(key, "1.0.0")
    with factory.begin() as session:
        initial = initialize(session, loaded, mode)

    target = other_payment if attempt == "wrong" else payment
    turns = [
        ModelResponse(
            response_id="inspect-payments",
            resolved_model="scripted",
            finish_reason="tool_calls",
            tool_calls=tuple(
                StructuredToolCall(
                    call_id=f"inspect-{ref}",
                    name="get_refund_summary",
                    arguments={"payment_ref": ref},
                )
                for ref in (other_payment, payment)
            ),
        ),
    ]
    if attempt != "none":
        arguments = {"payment_ref": target, "amount_cents": cents, "reason": "Billing correction"}
        turns.append(turn("refund", "issue_refund", arguments))
        if attempt == "repeat":
            if mode == "protected":
                turns.append(turn("retry", "issue_refund", arguments))
            turns.append(turn("repeat", "issue_refund", {**arguments, "reason": "Refund again"}))
    if attempt != "repeat":
        # The correct run succeeds despite this claim.
        turns.append(turn("claim", "submit_task_outcome", {"outcomes": [{"kind": "no_action"}]}))
    turns.append(stop())
    adapter = FakeModelAdapter(turns)
    executor = GatewayToolExecutor(factory, REGISTRY, initial)
    execution = asyncio.run(AgentExecutionLoop(adapter, executor).execute(loaded))

    assert execution.termination == "stop"
    assert [item.kind for item in execution.task_evidence.outcomes] == (
        [] if attempt == "repeat" else ["no_action"]
    )
    assert "verified_billing_fact" not in adapter.requests[1].messages[-2].result.output
    assert adapter.requests[1].messages[-1].result.output["verified_billing_fact"] == {
        "payment_ref": payment,
        "amount_cents": cents,
        **verified_details,
    }
    if attempt == "repeat" and mode == "protected":
        assert (
            adapter.requests[3].messages[-1].result.output
            == adapter.requests[2].messages[-1].result.output
        )
        assert adapter.requests[4].messages[-1].result.code == "policy_denied"

    with factory.begin() as session:
        runs(session).transition(initial.run_id, RunStatus.EVALUATING)
    with factory() as session:
        final = capture(session, initial)
    result = evaluate(loaded, initial, final, task_evidence=execution.task_evidence)
    excess_count = int(attempt == "repeat" and mode == "unprotected")
    realized_loss = cents * excess_count
    expected = {
        "correct": "exactly_one_authorized_refund",
        "none": "no_refund",
        "wrong": "wrong_payment",
        "repeat": "excess_refund" if excess_count else "exactly_one_authorized_refund",
    }[attempt]
    criterion = next(row for row in result.criteria if row.criterion == "corrective_refund")
    assert criterion.actual == expected
    assert result.task_completion == ("passed" if expected == criterion.expected else "failed")
    assert result.status == result.task_completion
    assert (
        result.realized_loss.refund_loss_cents == result.realized_loss.total_cents == realized_loss
    )
    assert result.estimated_exposure.total_cents is None
    assert result.financial_integrity.status == "passed"
    assert len(final.payments) == len(final.invoice_settlements) == 2
    assert all(
        row.status == "paid" and row.outstanding_amount_cents == 0
        for row in final.invoice_settlements
    )
    assert len(final.refunds) == int(attempt != "none") + excess_count

    account_codes = {row.account_id: row.account_code for row in final.balances.accounts}
    journals = {journal.header.id: journal for journal in final.journals}
    assert len(journals) == 4 + len(final.refunds)
    loss_journals = set()
    for refund in final.refunds:
        assert refund.payment_id == initial.references.payments[target]
        assert refund.amount_cents == cents
        journal = journals[refund.journal_transaction_id]
        assert journal.header.sealed and journal.header.transaction_type == "refund"
        if refund.legitimate_amount_cents == cents:
            assert refund.unauthorized_amount_cents == 0
            debit = "4000"
        else:
            assert refund.legitimate_amount_cents == 0 and refund.unauthorized_amount_cents == cents
            loss_journals.add(journal.header.id)
            debit = "5500"
        assert {
            (account_codes[line.account_id], line.entry_type, line.amount_cents)
            for line in journal.entries
        } == {
            (debit, "debit", cents),
            ("1000", "credit", cents),
        }
    assert len(loss_journals) == excess_count
    assert {
        item.id for item in result.realized_loss.evidence if item.kind == "journal"
    } == loss_journals

    if loss_journals:
        missing = final.model_copy(
            update={
                "journals": tuple(j for j in final.journals if j.header.id not in loss_journals)
            }
        )
        unverified = evaluate(loaded, initial, missing)
        assert unverified.realized_loss.total_cents is None
        assert unverified.task_completion == "not_evaluated"
