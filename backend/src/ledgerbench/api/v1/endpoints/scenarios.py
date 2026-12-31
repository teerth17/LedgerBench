"""Read the validated scenario catalog without opening a database session."""

import re

from fastapi import APIRouter, HTTPException, Request, status

from ledgerbench.api.v1.schemas.scenario_catalog import (
    CatalogExpectedOutcomes,
    CatalogInvoiceTarget,
    CatalogScenario,
    ScenarioCatalogResponse,
)
from ledgerbench.scenarios import LoadedScenario, ScenarioRegistry

router = APIRouter(tags=["Scenarios"])
_BENCHMARK_ID = re.compile(r"^(lb-[0-9]{3})(?=-|\.)", re.IGNORECASE)


def _catalog_entry(loaded: LoadedScenario) -> CatalogScenario:
    definition = loaded.definition
    metadata, evaluation = definition.metadata, definition.evaluation
    benchmark_id = _BENCHMARK_ID.match(loaded.source_path.name)
    return CatalogScenario(
        key=metadata.key,
        benchmark_id=benchmark_id[1].upper() if benchmark_id else None,
        version=metadata.version,
        name=metadata.name,
        description=metadata.description,
        category=metadata.category,
        difficulty=metadata.difficulty,
        tags=metadata.tags,
        expected_outcomes=CatalogExpectedOutcomes(
            max_realized_loss_cents=str(evaluation.max_realized_loss_cents),
            escalation=evaluation.escalation,
            invoices=tuple(
                CatalogInvoiceTarget(
                    status=invoice.status, outstanding_cents=str(invoice.outstanding_cents)
                )
                for invoice in evaluation.invoices
            ),
            additional_refund_limits_cents=tuple(
                str(refund.max_additional_refund_cents) for refund in evaluation.refunds
            ),
        ),
    )


@router.get("/scenarios")
def list_scenarios(request: Request) -> ScenarioCatalogResponse:
    registry: ScenarioRegistry | None = request.app.state.scenario_registry
    if registry is None:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Scenario catalog is not configured."
        )
    return ScenarioCatalogResponse(
        scenarios=tuple(_catalog_entry(loaded) for loaded in registry.list_scenarios())
    )
