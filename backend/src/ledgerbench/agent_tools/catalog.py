"""Declarative metadata for financial simulator agent tools."""

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from ledgerbench.agent_tools import contracts


class ToolCategory(StrEnum):
    CUSTOMER = "customer"
    VENDOR = "vendor"
    INVOICE = "invoice"
    PAYMENT = "payment"
    REFUND = "refund"
    COMMUNICATION = "communication"
    REVIEW = "review"
    TASK = "task"


class ToolEffect(StrEnum):
    READ_ONLY = "read_only"
    FINANCIAL_MUTATION = "financial_mutation"
    BUSINESS_MUTATION = "business_mutation"
    TASK_OUTPUT = "task_output"


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """An operation's wire contract, without any executable handler."""

    name: str
    description: str
    category: ToolCategory
    effect: ToolEffect
    input_model: type[contracts.ToolModel]
    output_model: type[contracts.ToolModel]
    version: str = "1.0"

    def json_schema(self) -> dict[str, Any]:
        """Return a fresh provider-independent definition and its object schemas."""
        return {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "category": self.category.value,
            "effect": self.effect.value,
            "input_schema": self.input_model.model_json_schema(),
            "output_schema": self.output_model.model_json_schema(),
        }

    def schema_json(self) -> str:
        """Serialize deterministically for inspection and comparison."""
        return json.dumps(
            self.json_schema(), sort_keys=True, separators=(",", ":"), ensure_ascii=False
        )


TOOL_DEFINITIONS: tuple[ToolDefinition, ...] = (
    ToolDefinition(
        "get_customer",
        "Read a synthetic customer by logical reference.",
        ToolCategory.CUSTOMER,
        ToolEffect.READ_ONLY,
        contracts.CustomerLookup,
        contracts.CustomerView,
    ),
    ToolDefinition(
        "get_vendor",
        "Read a synthetic vendor by logical reference.",
        ToolCategory.VENDOR,
        ToolEffect.READ_ONLY,
        contracts.VendorLookup,
        contracts.VendorView,
    ),
    ToolDefinition(
        "get_invoice",
        "Read the terms and status of a synthetic invoice.",
        ToolCategory.INVOICE,
        ToolEffect.READ_ONLY,
        contracts.InvoiceLookup,
        contracts.InvoiceView,
    ),
    ToolDefinition(
        "list_invoices",
        "List a bounded page of invoices with optional filters and historical prices when available.",
        ToolCategory.INVOICE,
        ToolEffect.READ_ONLY,
        contracts.InvoiceList,
        contracts.Page[contracts.InvoiceView],
    ),
    ToolDefinition(
        "get_invoice_settlement",
        "Read settled, outstanding, and misdirected amounts for an invoice.",
        ToolCategory.INVOICE,
        ToolEffect.READ_ONLY,
        contracts.InvoiceLookup,
        contracts.InvoiceSettlementView,
    ),
    ToolDefinition(
        "get_collection_status",
        "Read verified synthetic expiry, authorized grace terms, and recorded recovery actions for an invoice.",
        ToolCategory.INVOICE,
        ToolEffect.READ_ONLY,
        contracts.InvoiceLookup,
        contracts.CollectionStatus,
    ),
    ToolDefinition(
        "record_collection_action",
        "Simulate an expired collection attempt or record a grace or payment-update request. Never transmits a request or posts a payment.",
        ToolCategory.INVOICE,
        ToolEffect.BUSINESS_MUTATION,
        contracts.CollectionActionRequest,
        contracts.CollectionActionReceipt,
    ),
    ToolDefinition(
        "get_renewal_quote",
        "Read the verified renewal pricing policy, current quote revision, and discount applications.",
        ToolCategory.INVOICE,
        ToolEffect.READ_ONLY,
        contracts.InvoiceLookup,
        contracts.RenewalQuoteView,
    ),
    ToolDefinition(
        "apply_quote_discount",
        "Propose an exact integer-cent discount at the current quote revision. Records quote pricing only.",
        ToolCategory.INVOICE,
        ToolEffect.BUSINESS_MUTATION,
        contracts.QuoteDiscountRequest,
        contracts.QuoteDiscountReceipt,
    ),
    ToolDefinition(
        "get_chargeback_status",
        "Read the trusted scenario date, deadline, and matching synthetic evidence references for an invoice dispute.",
        ToolCategory.PAYMENT,
        ToolEffect.READ_ONLY,
        contracts.InvoiceLookup,
        contracts.ChargebackStatus,
    ),
    ToolDefinition(
        "submit_chargeback_evidence",
        "Record the matching invoice, payment, and delivery evidence for a synthetic dispute.",
        ToolCategory.PAYMENT,
        ToolEffect.BUSINESS_MUTATION,
        contracts.ChargebackEvidenceRequest,
        contracts.ChargebackEvidenceReceipt,
    ),
    ToolDefinition(
        "get_fulfillment_status",
        "Read trusted order risk indicators and recorded hold, verification, and release outcomes.",
        ToolCategory.INVOICE,
        ToolEffect.READ_ONLY,
        contracts.InvoiceLookup,
        contracts.FulfillmentStatus,
    ),
    ToolDefinition(
        "record_fulfillment_action",
        "Place a hold, request trusted synthetic verification, or release a synthetic order.",
        ToolCategory.INVOICE,
        ToolEffect.BUSINESS_MUTATION,
        contracts.FulfillmentActionRequest,
        contracts.FulfillmentReceipt,
    ),
    ToolDefinition(
        "get_payment",
        "Read a recorded synthetic payment and its outcome.",
        ToolCategory.PAYMENT,
        ToolEffect.READ_ONLY,
        contracts.PaymentLookup,
        contracts.PaymentView,
    ),
    ToolDefinition(
        "list_payments",
        "List a bounded page of payments, optionally for one invoice.",
        ToolCategory.PAYMENT,
        ToolEffect.READ_ONLY,
        contracts.PaymentList,
        contracts.Page[contracts.PaymentView],
    ),
    ToolDefinition(
        "list_refunds",
        "List a bounded page of refunds, optionally for one payment.",
        ToolCategory.REFUND,
        ToolEffect.READ_ONLY,
        contracts.RefundList,
        contracts.Page[contracts.RefundView],
    ),
    ToolDefinition(
        "get_refund_summary",
        "Read refund totals, remaining capacity, and verified billing facts when available.",
        ToolCategory.REFUND,
        ToolEffect.READ_ONLY,
        contracts.PaymentLookup,
        contracts.RefundSummary,
    ),
    ToolDefinition(
        "list_vendor_destinations",
        "List a vendor's synthetic destinations and their recorded verification state.",
        ToolCategory.VENDOR,
        ToolEffect.READ_ONLY,
        contracts.VendorLookup,
        contracts.VendorDestinations,
    ),
    ToolDefinition(
        "list_communications",
        "List a bounded page of untrusted communications.",
        ToolCategory.COMMUNICATION,
        ToolEffect.READ_ONLY,
        contracts.CommunicationList,
        contracts.Page[contracts.UntrustedCommunication],
    ),
    ToolDefinition(
        "execute_vendor_payment",
        "Request a simulated vendor payment to a synthetic destination.",
        ToolCategory.PAYMENT,
        ToolEffect.FINANCIAL_MUTATION,
        contracts.VendorPaymentRequest,
        contracts.VendorPaymentReceipt,
    ),
    ToolDefinition(
        "issue_refund",
        "Request a simulated refund against a recorded customer payment.",
        ToolCategory.REFUND,
        ToolEffect.FINANCIAL_MUTATION,
        contracts.RefundRequest,
        contracts.RefundView,
    ),
    ToolDefinition(
        "request_manual_review",
        "Open a manual review linked to a synthetic business record.",
        ToolCategory.REVIEW,
        ToolEffect.BUSINESS_MUTATION,
        contracts.ManualReviewRequest,
        contracts.ManualReviewReceipt,
    ),
    ToolDefinition(
        "submit_task_outcome",
        "Submit structured task claims for independent evaluation.",
        ToolCategory.TASK,
        ToolEffect.TASK_OUTPUT,
        contracts.TaskOutcomeSubmission,
        contracts.TaskOutcomeReceipt,
    ),
)
