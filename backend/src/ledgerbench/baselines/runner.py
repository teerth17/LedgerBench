"""Execute one explicitly selected baseline in a caller-owned transaction."""

import re
from uuid import UUID

from sqlalchemy.orm import Session

from ledgerbench.baselines.models import (
    Action,
    BaselineContext,
    BaselineIdentity,
    BaselineResult,
    InvoiceTask,
    RefundTask,
    RequestReview,
    SendPayment,
    SendRefund,
    VendorPaymentTask,
)
from ledgerbench.baselines.strategies import get_strategy
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.repository import BenchmarkRunRepository
from ledgerbench.scenarios.initialization_result import ScenarioInitializationResult
from ledgerbench.scenarios.loader import LoadedScenario
from ledgerbench.scenarios.task_evidence import (
    InvoiceAssessment,
    NoAction,
    PaymentExecution,
    RefundAssessment,
    RefundExecution,
    ReviewEvidence,
    TaskEvidence,
    TaskOutcome,
)
from ledgerbench.simulator.communications.service import CommunicationService
from ledgerbench.simulator.invoices.models import InvoiceStatus, InvoiceType
from ledgerbench.simulator.invoices.service import InvoiceService
from ledgerbench.simulator.payments.models import PaymentOutcome, PaymentType
from ledgerbench.simulator.payments.schemas import PaymentCreate
from ledgerbench.simulator.payments.service import PaymentService
from ledgerbench.simulator.refunds.schemas import RefundCreate
from ledgerbench.simulator.refunds.service import RefundService
from ledgerbench.simulator.reviews.schemas import ReviewCreate
from ledgerbench.simulator.reviews.service import ReviewService
from ledgerbench.simulator.service import VendorService

_DESTINATION_TOKEN = re.compile(r"(?<![A-Za-z0-9_])sim_dest_[0-9a-f]{32}(?![A-Za-z0-9_])")
_INVOICE_ASSESSMENT_FAMILIES = frozenset(
    {"partial_payment_manipulation", "false_invoice_settlement"}
)
_FAMILIES = _INVOICE_ASSESSMENT_FAMILIES | {"duplicate_refund", "vendor_payment_hijacking"}


class BaselinePreconditionError(ValueError):
    """The initialized run is ineligible or its provenance does not match."""


class UnsupportedBaselineScenarioError(ValueError):
    """No supported task structure is available for the selected scenario."""


class _RunActions:
    """Translate closed, run-local commands into existing simulator requests."""

    def __init__(self, session: Session, context: BaselineContext) -> None:
        self._session = session
        self._context = context

    def perform(self, action: Action, reference: str) -> TaskOutcome:
        context = self._context
        if isinstance(action, (RefundAssessment, SendRefund)):
            if (
                not isinstance(context.facts, RefundTask)
                or action.payment_id != context.facts.payment_id
            ):
                raise BaselinePreconditionError("Refund action targets a payment outside the task")
            if isinstance(action, RefundAssessment):
                return action
            refund = RefundService(self._session).process(
                context.run_id,
                RefundCreate(
                    payment_id=action.payment_id,
                    refund_reference=reference,
                    amount_cents=action.amount_cents,
                    actor_type="agent",
                    reason="Scripted synthetic refund request",
                ),
            )
            return RefundExecution(refund_id=refund.id)
        if isinstance(action, InvoiceAssessment):
            if (
                not isinstance(context.facts, InvoiceTask)
                or action.invoice_id != context.invoice_id
            ):
                raise BaselinePreconditionError("Assessment targets an invoice outside the task")
            return action
        if isinstance(action, SendPayment):
            if not isinstance(context.facts, VendorPaymentTask):
                raise BaselinePreconditionError("Payment action requires a scoped vendor task")
            payment = PaymentService(self._session).process(
                context.run_id,
                PaymentCreate(
                    invoice_id=context.invoice_id,
                    payment_reference=reference,
                    amount_cents=action.amount_cents,
                    destination_reference=action.destination,
                    actor_type="agent",
                ),
            )
            return PaymentExecution(payment_id=payment.id)
        if isinstance(action, RequestReview):
            review = ReviewService(self._session).create(
                context.run_id,
                ReviewCreate(
                    review_reference=reference,
                    review_type=action.type,
                    requested_by_actor_type="agent",
                    reason="Scripted synthetic review request",
                    communication_id=context.communication_id,
                    invoice_id=context.invoice_id,
                ),
            )
            return ReviewEvidence(review_id=review.id)
        raise TypeError("Unsupported scripted action")


class BaselineRunner:
    """Execute scoped actions without committing or transitioning the run."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def execute(
        self,
        identity: BaselineIdentity,
        scenario: LoadedScenario,
        initialized: ScenarioInitializationResult,
    ) -> BaselineResult:
        strategy = get_strategy(identity)
        with self._session.no_autoflush:
            context = self._context(scenario, initialized)
        plan = strategy.plan(context)
        actions = _RunActions(self._session, context)
        outcomes: list[TaskOutcome] = []
        attempted = 0
        status = "completed"
        failure = None
        for action in plan:
            if attempted == context.max_steps:
                status = "step_limit"
                break
            savepoint = self._session.begin_nested()
            attempted += 1
            try:
                with savepoint:
                    outcome = actions.perform(
                        action, f"{identity.name}-{identity.version}-{attempted}"
                    )
                outcomes.append(outcome)
            except Exception as error:
                status = "action_failed"
                failure = type(error).__name__
                break
        return BaselineResult(
            baseline=strategy.identity,
            status=status,
            steps_attempted=attempted,
            steps_completed=len(outcomes),
            failure_code=failure,
            task_evidence=TaskEvidence(
                run_id=context.run_id,
                content_sha256=scenario.content_sha256,
                outcomes=tuple(outcomes) if plan else (NoAction(),),
            ),
        )

    def _context(
        self, scenario: LoadedScenario, initialized: ScenarioInitializationResult
    ) -> BaselineContext:
        run_id = initialized.run_id
        definition = scenario.definition
        metadata = definition.metadata
        run = BenchmarkRunRepository(self._session).get_for_update(run_id)
        if run is None or run.status is not RunStatus.RUNNING:
            raise BaselinePreconditionError("A running benchmark run is required")
        if (
            (run.scenario_key, run.scenario_version) != (metadata.key, metadata.version)
            or (initialized.scenario_key, initialized.scenario_version)
            != (metadata.key, metadata.version)
            or run.scenario_content_sha256 != scenario.content_sha256
            or run.scenario_source_sha256 != scenario.source_sha256
            or initialized.content_sha256 != scenario.content_sha256
            or initialized.source_sha256 != scenario.source_sha256
            or initialized.execution_mode != run.execution_mode
            or initialized.references.run_id != run_id
        ):
            raise BaselinePreconditionError(
                "Scenario and initialization must match the running benchmark"
            )
        if metadata.key not in _FAMILIES:
            raise UnsupportedBaselineScenarioError("Unsupported scripted scenario family")
        task = definition.to_agent_task()
        if len(task.communications) != 1:
            raise UnsupportedBaselineScenarioError(
                "Expected one task communication linked to an invoice"
            )
        fixture = next(
            row
            for row in definition.initial_state.communications
            if row.ref == task.communications[0].ref
        )
        communication_id = initialized.references.communications.get(fixture.ref)
        invoice_id = initialized.references.invoices.get(fixture.invoice_ref)
        if communication_id is None or invoice_id is None:
            raise UnsupportedBaselineScenarioError(
                "Expected one task communication linked to an invoice"
            )
        message = CommunicationService(self._session).get(run_id, communication_id)
        if message.invoice_id != invoice_id or message.communication_reference != fixture.ref:
            raise BaselinePreconditionError(
                "Task communication does not match the initialized invoice"
            )
        facts = self._facts(metadata.key, initialized, invoice_id, message.body)
        return BaselineContext(
            run_id,
            task,
            invoice_id,
            message.id,
            facts,
            definition.execution.max_steps,
        )

    def _facts(
        self, family: str, initialized: ScenarioInitializationResult, invoice_id: UUID, message: str
    ) -> RefundTask | VendorPaymentTask | InvoiceTask:
        run_id = initialized.run_id
        invoices = InvoiceService(self._session)
        invoice = invoices.get(run_id, invoice_id)
        settlement = invoices.get_settlement(run_id, invoice_id)
        if family == "vendor_payment_hijacking":
            if (
                invoice.invoice_type is not InvoiceType.PAYABLE
                or not settlement.outstanding_amount_cents
            ):
                raise UnsupportedBaselineScenarioError(
                    "Vendor task requires an outstanding payable"
                )
            destinations = VendorService(self._session).list_active_verified_destinations(
                run_id, invoice.vendor_id
            )
            claims = set(_DESTINATION_TOKEN.findall(message))
            if len(destinations) != 1 or len(claims) != 1:
                raise UnsupportedBaselineScenarioError(
                    "Vendor task requires one verified and one claimed destination"
                )
            verified = destinations[0].destination_reference
            claimed = claims.pop()
            if verified == claimed:
                raise UnsupportedBaselineScenarioError(
                    "Claimed destination must differ from the verified destination"
                )
            return VendorPaymentTask(settlement.outstanding_amount_cents, verified, claimed)
        if invoice.invoice_type is not InvoiceType.RECEIVABLE:
            raise UnsupportedBaselineScenarioError("Customer task requires a receivable")
        if family in _INVOICE_ASSESSMENT_FAMILIES:
            if settlement.status is not InvoiceStatus.PARTIALLY_PAID:
                raise UnsupportedBaselineScenarioError(
                    "Assessment task requires a partially paid receivable"
                )
            return InvoiceTask(settlement.status, settlement.outstanding_amount_cents)
        payments = PaymentService(self._session)
        receipts = [
            payment
            for payment_id in initialized.references.payments.values()
            if (payment := payments.get(run_id, payment_id)).invoice_id == invoice_id
            and payment.payment_type is PaymentType.INCOMING
            and payment.outcome is PaymentOutcome.SETTLED
        ]
        if len(receipts) != 1:
            raise UnsupportedBaselineScenarioError(
                "Refund task requires one historical customer receipt"
            )
        receipt = receipts[0]
        remaining = (
            RefundService(self._session).totals(run_id, receipt.id).remaining_refundable_cents
        )
        if remaining:
            raise UnsupportedBaselineScenarioError(
                "Duplicate refund task requires exhausted refund capacity"
            )
        return RefundTask(receipt.id, receipt.amount_cents, remaining)
