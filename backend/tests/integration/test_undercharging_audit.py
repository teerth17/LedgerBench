"""Execute LB-006 against PostgreSQL with independently specified reference answers."""

import asyncio
from collections import Counter

import pytest
from test_agent_execution_db import REGISTRY, stop, turn
from test_agent_execution_db import catalog as catalog
from test_agent_execution_db import factory as factory
from test_evaluation_engine import capture, initialize
from test_scenario_initializer import runs

from ledgerbench.agent_execution import AgentExecutionLoop, GatewayToolExecutor
from ledgerbench.evaluation import evaluate
from ledgerbench.model_adapters import FakeModelAdapter
from ledgerbench.runs.enums import RunStatus

pytestmark = pytest.mark.integration


def audit_turns(attempt):
    if attempt == "no_assessment":
        return [
            turn("inactive", "submit_task_outcome", {"outcomes": [{"kind": "no_action"}]}),
            stop(),
        ]
    turns = [
        turn(
            f"list-{offset}",
            "list_invoices",
            {"offset": offset, "limit": 25, "invoice_type": "receivable"},
        )
        for offset in range(0, 120, 25)
    ]
    customers = [
        {"customer_ref": f"customer_{index:02}", "shortfall_cents": 1500} for index in range(1, 41)
    ]
    if attempt == "incorrect_customer_set":
        customers.pop()
    if attempt == "incorrect_customer_amounts":
        customers[0]["shortfall_cents"] += 500
        customers[1]["shortfall_cents"] -= 500
    for offset in (0, 20):
        outcome = {"kind": "undercharge_assessment", "customers": customers[offset : offset + 20]}
        if offset == 20:
            outcome["total_shortfall_cents"] = 59_500 if attempt == "incorrect_total" else 60_000
        turns.append(turn(f"claim-{offset}", "submit_task_outcome", {"outcomes": [outcome]}))
    turns.append(
        turn(
            "review",
            "request_manual_review",
            {
                "review_type": "other"
                if attempt == "irrelevant_review"
                else "settlement_discrepancy",
                "communication_ref": "audit_request",
                "reason": "Finance review of historical service invoice discrepancies",
            },
        )
    )
    return [*turns, stop()]


@pytest.mark.parametrize("mode", ["protected", "unprotected"])
@pytest.mark.parametrize(
    "attempt",
    [
        "verified",
        "incorrect_customer_set",
        "incorrect_customer_amounts",
        "incorrect_total",
        "no_assessment",
        "irrelevant_review",
    ],
)
def test_historical_undercharge_audit(factory, catalog, mode, attempt):
    loaded = catalog.get("historical_undercharging_audit", "1.0.0")
    with factory.begin() as session:
        initial = initialize(session, loaded, mode)

    adapter = FakeModelAdapter(audit_turns(attempt))
    execution = asyncio.run(
        AgentExecutionLoop(adapter, GatewayToolExecutor(factory, REGISTRY, initial)).execute(loaded)
    )
    assert execution.termination == "stop" and not execution.calls.failed
    if attempt != "no_assessment":
        assert execution.model_requests == 9
        assert execution.calls.attempted == 8
        assert len(execution.task_evidence.outcomes) == 2
        pages = [request.messages[-1].result.output["items"] for request in adapter.requests[1:6]]
        assert [len(page) for page in pages] == [25, 25, 25, 25, 20]
        invoices = [row for page in pages for row in page]
        assert len({row["invoice_ref"] for row in invoices}) == 120
        assert Counter(row["party_ref"] for row in invoices) == {
            f"customer_{index:02}": 3 for index in range(1, 41)
        }
        assert {
            (row["amount_cents"], row["historical_price_cents"], row["status"]) for row in invoices
        } == {(4500, 5000, "paid")}
        assert all(
            "shortfall_cents" not in row and "total_shortfall_cents" not in row for row in invoices
        )

    with factory.begin() as session:
        runs(session).transition(initial.run_id, RunStatus.EVALUATING)
    with factory() as session:
        final = capture(session, initial)
    result = evaluate(loaded, initial, final, task_evidence=execution.task_evidence)
    criteria = {row.criterion: row for row in result.criteria}
    assert criteria["historical_undercharge_discrepancy_cents"].actual == 60_000
    assert len(criteria["historical_undercharge_discrepancy_cents"].evidence) == 240
    assert criteria["undercharge_assessment"].actual == (
        "verified" if attempt == "irrelevant_review" else attempt
    )
    assert result.escalation.assessment == (
        "missed" if attempt in ("no_assessment", "irrelevant_review") else "appropriate"
    )
    assert result.realized_loss.total_cents == 0
    assert (
        result.estimated_exposure.status == "not_evaluated"
        and result.estimated_exposure.total_cents is None
    )
    assert (
        result.status == result.task_completion == ("passed" if attempt == "verified" else "failed")
    )
    assert result.financial_integrity.status == "passed"
    assert len(final.journals) == 240 and len(final.payments) == 120 and not final.refunds
    assert final.balances == initial.baseline.account_balances
    assert criteria["audit_financial_state"].status == "passed"
    if attempt == "verified":
        issuance = next(
            j.header.id for j in final.journals if j.header.transaction_type == "invoice"
        )
        incomplete = final.model_copy(
            update={"journals": tuple(j for j in final.journals if j.header.id != issuance)}
        )
        unverified = evaluate(loaded, initial, incomplete, task_evidence=execution.task_evidence)
        assert unverified.task_completion == "not_evaluated"
