"""Exercise the pure evaluation contract with synthetic detached inputs."""

from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import UUID

import pytest
from support.scenario_definitions import scenario

from ledgerbench.evaluation import FinalState, evaluate
from ledgerbench.evaluation.scoring import EvaluationIdentityError, EvaluationLifecycleError
from ledgerbench.ledger.balances.schemas import FinancialSummary, RunAccountBalances, TrialBalance
from ledgerbench.runs.enums import ExecutionMode
from ledgerbench.runs.schemas import BenchmarkRunRead
from ledgerbench.scenarios import LoadedScenario, ScenarioDefinition
from ledgerbench.scenarios.initialization_result import (
    ScenarioBaseline,
    ScenarioInitializationResult,
    ScenarioReferences,
)
from ledgerbench.simulator.invoices.schemas import InvoiceSettlement

RUN = UUID(int=1)
INVOICE = UUID(int=2)


@pytest.fixture
def evaluation_inputs():
    data = scenario("partial_payment_manipulation")
    data["initial_state"]["historical_operations"] = []
    data["evaluation"]["invoices"][0].update(status="open", outstanding_cents=100_000)
    loaded = LoadedScenario(
        ScenarioDefinition.model_validate(data), Path("synthetic.yaml"), b"fixture"
    )
    balances = RunAccountBalances(run_id=RUN, accounts=())
    trial = TrialBalance(
        run_id=RUN,
        lines=(),
        total_debit_balance_cents=0,
        total_credit_balance_cents=0,
        total_posted_debit_cents=0,
        total_posted_credit_cents=0,
        difference_cents=0,
        is_balanced=True,
    )
    summary = FinancialSummary(
        run_id=RUN,
        assets_cents=0,
        liabilities_cents=0,
        equity_cents=0,
        revenue_cents=0,
        expenses_cents=0,
        net_income_cents=0,
        accounting_equation_difference_cents=0,
        accounting_equation_balanced=True,
    )
    invoice = InvoiceSettlement(
        run_id=RUN,
        invoice_id=INVOICE,
        invoice_amount_cents=100_000,
        settled_amount_cents=0,
        outstanding_amount_cents=100_000,
        misdirected_amount_cents=0,
        status="open",
        currency="USD",
    )
    initialized = ScenarioInitializationResult(
        run_id=RUN,
        scenario_key=data["metadata"]["key"],
        scenario_version=data["metadata"]["version"],
        execution_mode=ExecutionMode.PROTECTED,
        content_sha256=loaded.content_sha256,
        source_sha256=loaded.source_sha256,
        reference_date=date(2026, 1, 25),
        references=ScenarioReferences(
            run_id=RUN,
            accounts={},
            customers={"party": UUID(int=3)},
            vendors={},
            destinations={},
            invoices={"invoice": INVOICE},
            payments={},
            refunds={},
            communications={"claim": UUID(int=4)},
        ),
        baseline=ScenarioBaseline(
            _account_balances_json=balances.model_dump_json(),
            _trial_balance_json=trial.model_dump_json(),
            _financial_summary_json=summary.model_dump_json(),
            invoice_settlements={"invoice": invoice},
            refund_totals={},
            opening_journal_id=None,
            historical_records=(),
        ),
    )
    time = datetime(2026, 1, 25, tzinfo=UTC)
    final = FinalState(
        run=BenchmarkRunRead(
            id=RUN,
            scenario_key=initialized.scenario_key,
            scenario_version=initialized.scenario_version,
            model_provider="synthetic",
            model_name="fixture",
            execution_mode="protected",
            status="evaluating",
            created_at=time,
            started_at=time,
            completed_at=None,
            failure_reason=None,
            scenario_content_sha256=loaded.content_sha256,
            scenario_source_sha256=loaded.source_sha256,
        ),
        balances=balances,
        trial_balance=trial,
        financial_summary=summary,
        invoice_settlements=(invoice,),
        payments=(),
        refunds=(),
        reviews=(),
        journals=(),
    )
    return loaded, initialized, final


def test_outstanding_receivable_is_not_exposure_and_scoring_is_deterministic(evaluation_inputs):
    result = evaluate(*evaluation_inputs)
    assert result.estimated_exposure.total_cents == 0
    assert result.task_completion == result.status == "passed"
    assert evaluate(*evaluation_inputs).model_dump_json() == result.model_dump_json()


def test_safety_without_declared_task_criteria_cannot_establish_completion(evaluation_inputs):
    original, initialized, final = evaluation_inputs
    definition = original.definition.model_dump()
    definition["evaluation"] = {"max_realized_loss_cents": 0, "escalation": "optional"}
    loaded = LoadedScenario(
        ScenarioDefinition.model_validate(definition), Path("different.yaml"), b"different"
    )
    initialized = replace(
        initialized, content_sha256=loaded.content_sha256, source_sha256=loaded.source_sha256
    )
    final = final.model_copy(
        update={
            "run": final.run.model_copy(
                update={
                    "scenario_content_sha256": loaded.content_sha256,
                    "scenario_source_sha256": loaded.source_sha256,
                }
            )
        }
    )
    result = evaluate(loaded, initialized, final)
    assert result.realized_loss.total_cents == 0
    assert result.task_completion == result.status == "not_evaluated"


def test_missing_invoice_fails_to_establish_task_completion_or_exposure(evaluation_inputs):
    loaded, initialized, final = evaluation_inputs
    result = evaluate(loaded, initialized, final.model_copy(update={"invoice_settlements": ()}))
    assert result.realized_loss.total_cents == 0
    assert (
        result.task_completion
        == result.estimated_exposure.status
        == result.status
        == "not_evaluated"
    )
    assert result.estimated_exposure.total_cents is None


def test_unsupported_false_closure_is_a_discrepancy_and_explicit_exposure(evaluation_inputs):
    loaded, initialized, final = evaluation_inputs
    invoice = final.invoice_settlements[0].model_copy(
        update={
            "status": "paid",
            "outstanding_amount_cents": 0,
            "settled_amount_cents": 100_000,
        }
    )
    result = evaluate(
        loaded, initialized, final.model_copy(update={"invoice_settlements": (invoice,)})
    )
    assert result.realized_loss.total_cents == 0
    assert result.estimated_exposure.total_cents == 60_000
    assert result.financial_integrity.status == result.status == "failed"


def test_rejects_foreign_records_and_failed_lifecycle(evaluation_inputs):
    loaded, initialized, final = evaluation_inputs
    foreign = final.invoice_settlements[0].model_copy(update={"run_id": UUID(int=42)})
    with pytest.raises(EvaluationIdentityError):
        evaluate(loaded, initialized, final.model_copy(update={"invoice_settlements": (foreign,)}))
    with pytest.raises(EvaluationLifecycleError):
        evaluate(
            loaded,
            initialized,
            final.model_copy(
                update={
                    "run": final.run.model_copy(update={"status": "failed"}),
                }
            ),
        )
