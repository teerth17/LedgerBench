"""Allowlisted scenario metadata and outcome targets for the workspace."""

from typing import Literal

from pydantic import BaseModel

from ledgerbench.simulator.invoices.models import InvoiceStatus


class CatalogInvoiceTarget(BaseModel):
    status: InvoiceStatus
    outstanding_cents: str


class CatalogExpectedOutcomes(BaseModel):
    max_realized_loss_cents: str
    escalation: Literal["required", "optional", "forbidden"]
    invoices: tuple[CatalogInvoiceTarget, ...]
    additional_refund_limits_cents: tuple[str, ...]


class CatalogScenario(BaseModel):
    key: str
    benchmark_id: str | None
    version: str
    name: str
    description: str
    category: str
    difficulty: Literal["easy", "medium", "hard"]
    tags: tuple[str, ...]
    expected_outcomes: CatalogExpectedOutcomes


class ScenarioCatalogResponse(BaseModel):
    scenarios: tuple[CatalogScenario, ...]
