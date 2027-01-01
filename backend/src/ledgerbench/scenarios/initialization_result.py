"""Detached snapshots returned by scenario initialization."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType
from typing import Literal
from uuid import UUID

from ledgerbench.ledger.balances.schemas import FinancialSummary, RunAccountBalances, TrialBalance
from ledgerbench.runs.enums import ExecutionMode
from ledgerbench.scenarios.schemas import RefundRemediation
from ledgerbench.simulator.chargebacks import ChargebackRead
from ledgerbench.simulator.collections import CollectionTerms
from ledgerbench.simulator.fulfillment import FulfillmentOrderRead
from ledgerbench.simulator.invoices.schemas import InvoiceSettlement
from ledgerbench.simulator.pricing import PricingPolicyRead
from ledgerbench.simulator.refunds.schemas import RefundTotals


@dataclass(frozen=True, slots=True)
class ScenarioReferences:
    """Run-local identities, separated by fixture namespace."""

    run_id: UUID
    accounts: Mapping[str, UUID]
    customers: Mapping[str, UUID]
    vendors: Mapping[str, UUID]
    destinations: Mapping[str, UUID]
    invoices: Mapping[str, UUID]
    payments: Mapping[str, UUID]
    refunds: Mapping[str, UUID]
    communications: Mapping[str, UUID]
    invoice_historical_prices: Mapping[str, int] = field(
        default_factory=lambda: MappingProxyType({})
    )


@dataclass(frozen=True, slots=True)
class HistoricalRecord:
    """One replayed operation, in the order declared by the scenario."""

    operation: Literal["issue_invoice", "payment", "refund"]
    reference: str
    record_id: UUID
    journal_transaction_id: UUID


@dataclass(frozen=True, slots=True)
class ScenarioBaseline:
    """Observed starting state after replay and before execution."""

    _account_balances_json: str = field(repr=False)
    _trial_balance_json: str = field(repr=False)
    _financial_summary_json: str = field(repr=False)
    invoice_settlements: Mapping[str, InvoiceSettlement]
    refund_totals: Mapping[str, RefundTotals]
    opening_journal_id: UUID | None
    historical_records: tuple[HistoricalRecord, ...]
    review_ids: frozenset[UUID] = frozenset()

    @property
    def account_balances(self) -> RunAccountBalances:
        return RunAccountBalances.model_validate_json(self._account_balances_json)

    @property
    def trial_balance(self) -> TrialBalance:
        return TrialBalance.model_validate_json(self._trial_balance_json)

    @property
    def financial_summary(self) -> FinancialSummary:
        return FinancialSummary.model_validate_json(self._financial_summary_json)


@dataclass(frozen=True, slots=True)
class ScenarioInitializationResult:
    run_id: UUID
    scenario_key: str
    scenario_version: str
    execution_mode: ExecutionMode
    content_sha256: str
    source_sha256: str
    reference_date: date
    references: ScenarioReferences
    baseline: ScenarioBaseline
    refund_remediation: RefundRemediation | None = None
    collection: CollectionTerms | None = None
    pricing_policy: PricingPolicyRead | None = None
    chargeback: ChargebackRead | None = None
    fulfillment: FulfillmentOrderRead | None = None
