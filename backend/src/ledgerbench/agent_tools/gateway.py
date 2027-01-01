"""Run-bound execution of the explicitly implemented tool catalog."""

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, SessionTransaction

from ledgerbench.agent_tools.catalog import TOOL_DEFINITIONS, ToolDefinition, ToolEffect
from ledgerbench.agent_tools.contracts import ToolModel
from ledgerbench.agent_tools.gateway_types import (
    ToolCall,
    ToolErrorCode,
    ToolExecution,
    ToolExecutionContext,
    ToolFailure,
    ToolSuccess,
)
from ledgerbench.agent_tools.handlers import (
    TOOL_HANDLERS,
    FulfillmentSubmission,
    OutcomeSubmission,
    QuoteDiscountSubmission,
    ToolHandlers,
)
from ledgerbench.agent_tools.references import InvalidToolProjectionError, InvalidToolReferenceError
from ledgerbench.agent_tools.registry import (
    ToolRegistry,
    ToolVersionMismatchError,
    UnknownToolError,
)
from ledgerbench.idempotency.contracts import (
    EFFECT_FIELDS,
    IdempotencyStatus,
    IdempotentExecution,
    key_digest,
    request_fingerprint,
    success_output,
)
from ledgerbench.idempotency.models import FinancialIdempotencyRecord
from ledgerbench.ledger.enums import ActorType
from ledgerbench.ledger.exceptions import InvalidJournalPostingError, LedgerAccountNotFoundError
from ledgerbench.runs.enums import ExecutionMode, RunStatus
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.simulator.chargebacks import InvalidChargebackEvidenceError
from ledgerbench.simulator.collections import InvalidCollectionActionError
from ledgerbench.simulator.communications.service import CommunicationNotFoundError
from ledgerbench.simulator.exceptions import SimulatorRecordNotFoundError
from ledgerbench.simulator.fulfillment import InvalidFulfillmentActionError
from ledgerbench.simulator.invoices.exceptions import InvoiceNotFoundError
from ledgerbench.simulator.payments.exceptions import InvalidPaymentError, PaymentNotFoundError
from ledgerbench.simulator.pricing import InvalidQuoteDiscountError
from ledgerbench.simulator.refunds.exceptions import InvalidRefundError, RefundNotFoundError
from ledgerbench.simulator.reviews.service import InvalidReviewError, ReviewNotFoundError

if TYPE_CHECKING:
    from ledgerbench.guardrails.approvals import ApprovalRequirements

_MUTATIONS = {ToolEffect.FINANCIAL_MUTATION, ToolEffect.BUSINESS_MUTATION}
_MISSING_REFERENCE = (
    InvalidToolReferenceError,
    SimulatorRecordNotFoundError,
    InvoiceNotFoundError,
    PaymentNotFoundError,
    RefundNotFoundError,
    CommunicationNotFoundError,
    ReviewNotFoundError,
)
_DOMAIN_REJECTION = (
    InvalidFulfillmentActionError,
    InvalidChargebackEvidenceError,
    InvalidQuoteDiscountError,
    InvalidCollectionActionError,
    InvalidPaymentError,
    InvalidRefundError,
    InvalidReviewError,
    InvalidJournalPostingError,
    LedgerAccountNotFoundError,
)
_MESSAGES = {
    ToolErrorCode.REVIEW_REQUIRED: "The financial request requires human review.",
    ToolErrorCode.POLICY_DENIED: "The financial request was denied by policy.",
    ToolErrorCode.UNKNOWN_TOOL: "Tool is unavailable in this catalog.",
    ToolErrorCode.VERSION_MISMATCH: "Requested tool version is unavailable.",
    ToolErrorCode.INVALID_ARGUMENTS: "Arguments do not satisfy the tool input contract.",
    ToolErrorCode.INVALID_CONTEXT: "Execution context does not match the selected run and catalog.",
    ToolErrorCode.INVALID_LIFECYCLE: "Tool execution requires a running benchmark run.",
    ToolErrorCode.INVALID_REFERENCE: "A reference is unavailable for this operation.",
    ToolErrorCode.DOMAIN_FAILURE: "The simulator rejected the operation.",
    ToolErrorCode.INVALID_OUTPUT: "The operation did not produce a valid tool response.",
    ToolErrorCode.EXECUTION_ERROR: "Tool execution failed.",
}


class GatewayConfigurationError(ValueError):
    """The selected catalog is incompatible with the implemented gateway."""


class ToolGateway:
    """Execute a selected tool catalog within the caller's transaction."""

    def __init__(
        self, session: Session, registry: ToolRegistry, context: ToolExecutionContext
    ) -> None:
        self.validate_registry(registry)
        self._session = session
        self._registry = registry
        self._context = context

    @staticmethod
    def validate_registry(registry: ToolRegistry) -> None:
        """Verify that every selected contract has a compatible gateway handler."""
        supported = {definition.name: definition for definition in TOOL_DEFINITIONS}
        if TOOL_HANDLERS.keys() != supported.keys():
            raise GatewayConfigurationError("Gateway handlers do not match the default catalog.")
        for schema in registry.export_catalog():
            name = schema["name"]
            definition = supported.get(name)
            if (
                definition is None
                or registry.get(name) != definition
                or schema != definition.json_schema()
            ):
                raise GatewayConfigurationError(
                    "Selected tool contract is incompatible with its handler."
                )

    def execute_agent(
        self, call: ToolCall, *, approval: "ApprovalRequirements | None" = None
    ) -> ToolExecution:
        """Route an agent call. Both branches verify the mode against the persisted run."""
        if (
            self._context.execution_mode != ExecutionMode.PROTECTED
            or call.name not in EFFECT_FIELDS
        ):
            return self.execute(call)

        # These trusted entry points themselves use the gateway's keyed transaction.
        from ledgerbench.guardrails.approvals import DEFAULT_APPROVAL_REQUIREMENTS
        from ledgerbench.guardrails.payees import execute_protected_payment
        from ledgerbench.guardrails.refunds import execute_protected_refund
        from ledgerbench.idempotency.trace import trace_outcome

        prepared = self._prepare(call)
        if isinstance(prepared, ToolExecution):
            return prepared
        definition, arguments = prepared
        key = f"agent-v1:{request_fingerprint(definition, arguments)}"
        snapshot = call.model_copy(update={"arguments": arguments.model_dump(mode="json")})
        protect = (
            execute_protected_refund
            if definition.name == "issue_refund"
            else execute_protected_payment
        )
        outcome = protect(
            self._session,
            self._registry,
            self._context,
            snapshot,
            key=key,
            approval=approval if approval is not None else DEFAULT_APPROVAL_REQUIREMENTS,
        )
        return replace(
            outcome.result.execution,
            trace_outcome=trace_outcome(outcome.result, policy=outcome.policy),
        )

    def execute(self, call: ToolCall) -> ToolExecution:
        """Run the simulator primitive for trusted callers. Agent ingress uses execute_agent."""
        prepared = self._prepare(call)
        if isinstance(prepared, ToolExecution):
            return prepared
        definition, arguments = prepared
        mutation = definition.effect in _MUTATIONS
        with self._session.no_autoflush:
            if error := self._run_error(lock=mutation):
                return self._failure(call, error)
            if not mutation:
                return self._execute_validated(call, definition, arguments)

        # SQLAlchemy flushes pending caller work before creating a savepoint.
        # Failure here affects the outer transaction and must reach its owner.
        savepoint = self._session.begin_nested()
        return self._execute_validated(call, definition, arguments, savepoint)

    def execute_idempotent(self, call: ToolCall, *, key: str | None = None) -> IdempotentExecution:
        """Use a trusted command key in the caller's existing database transaction."""
        return self._execute_idempotent(call, key=key)

    def _execute_idempotent(
        self,
        call: ToolCall,
        *,
        key: str | None,
        before_dispatch: Callable[[ToolModel], ToolErrorCode | None] | None = None,
    ) -> IdempotentExecution:
        if key is None:
            return self._idempotency_rejection(
                call, IdempotencyStatus.KEY_REQUIRED, "An idempotency key is required."
            )
        try:
            digest = key_digest(key)
        except ValueError:
            return self._idempotency_rejection(
                call, IdempotencyStatus.INVALID_KEY, "The idempotency key is invalid."
            )
        prepared = self._prepare(call)
        if isinstance(prepared, ToolExecution):
            return IdempotentExecution(IdempotencyStatus.EXECUTION_FAILED, prepared)
        definition, arguments = prepared
        if (
            definition.name not in EFFECT_FIELDS
            or definition.effect is not ToolEffect.FINANCIAL_MUTATION
        ):
            return self._idempotency_rejection(
                call,
                IdempotencyStatus.UNSUPPORTED_OPERATION,
                "The operation does not support idempotency.",
            )

        scope = {
            "run_id": self._context.run_id,
            "operation": definition.name,
            "key_digest": digest,
        }
        fingerprint = request_fingerprint(definition, arguments)
        with self._session.no_autoflush:
            if error := self._run_error(lock=True):
                return IdempotentExecution(
                    IdempotencyStatus.EXECUTION_FAILED, self._failure(call, error)
                )
            record = self._session.execute(
                select(
                    FinancialIdempotencyRecord.request_fingerprint,
                    FinancialIdempotencyRecord.output,
                ).filter_by(**scope)
            ).one_or_none()
        if record is not None:
            if fingerprint != record.request_fingerprint:
                return self._idempotency_rejection(
                    call,
                    IdempotencyStatus.CONFLICT,
                    "The idempotency key already identifies a different request.",
                )
            try:
                output = success_output(definition, record.output)
            except (ValueError, KeyError, TypeError):
                return IdempotentExecution(
                    IdempotencyStatus.EXECUTION_FAILED,
                    self._failure(call, ToolErrorCode.INVALID_OUTPUT),
                )
            return IdempotentExecution(
                IdempotencyStatus.REPLAYED,
                ToolExecution(ToolSuccess(call_id=call.call_id, output=output)),
            )

        def record_success(response: ToolSuccess) -> None:
            try:
                output = success_output(definition, response.output)
            except (ValueError, KeyError, TypeError):
                raise InvalidToolProjectionError() from None
            field = EFFECT_FIELDS[definition.name]
            reference = {
                "payment_reference" if field == "payment_ref" else "refund_reference": output[field]
            }
            self._session.add(
                FinancialIdempotencyRecord(
                    **scope, request_fingerprint=fingerprint, output=output, **reference
                )
            )
            self._session.flush()

        savepoint = self._session.begin_nested()
        execution = self._execute_validated(
            call,
            definition,
            arguments,
            savepoint,
            record_success=record_success,
            before_dispatch=before_dispatch,
        )
        if isinstance(execution.response, ToolSuccess):
            status = IdempotencyStatus.EXECUTED
        elif execution.response.code is ToolErrorCode.POLICY_DENIED:
            status = IdempotencyStatus.POLICY_DENIED
        elif execution.response.code is ToolErrorCode.REVIEW_REQUIRED:
            status = IdempotencyStatus.REVIEW_REQUIRED
        else:
            status = IdempotencyStatus.EXECUTION_FAILED
        return IdempotentExecution(status, execution)

    @staticmethod
    def _idempotency_rejection(
        call: ToolCall, status: IdempotencyStatus, message: str
    ) -> IdempotentExecution:
        code = (
            ToolErrorCode.DOMAIN_FAILURE
            if status is IdempotencyStatus.CONFLICT
            else ToolErrorCode.INVALID_ARGUMENTS
        )
        return IdempotentExecution(
            status, ToolExecution(ToolFailure(call_id=call.call_id, code=code, message=message))
        )

    def _prepare(self, call: ToolCall) -> tuple[ToolDefinition, ToolModel] | ToolExecution:
        try:
            definition = self._registry.get(call.name, version=call.version)
        except UnknownToolError:
            return self._failure(call, ToolErrorCode.UNKNOWN_TOOL)
        except ToolVersionMismatchError:
            return self._failure(call, ToolErrorCode.VERSION_MISMATCH)

        try:
            arguments = definition.input_model.model_validate(call.arguments)
        except ValidationError:
            return self._failure(call, ToolErrorCode.INVALID_ARGUMENTS)
        return definition, arguments

    def _run_error(self, *, lock: bool = False) -> ToolErrorCode | None:
        context = self._context
        if (
            context.references.run_id != context.run_id
            or context.actor_type is not ActorType.AGENT
            or context.registry_fingerprint != self._registry.fingerprint
        ):
            return ToolErrorCode.INVALID_CONTEXT
        # Select fresh columns without replacing any caller-owned dirty ORM state.
        statement = select(
            BenchmarkRun.status, BenchmarkRun.execution_mode, BenchmarkRun.scenario_content_sha256
        ).where(BenchmarkRun.id == context.run_id)
        if lock:
            statement = statement.with_for_update()
        row = self._session.execute(statement).one_or_none()
        if row is None or row.status != RunStatus.RUNNING:
            return ToolErrorCode.INVALID_LIFECYCLE
        if (
            row.scenario_content_sha256 is None
            or row.execution_mode != context.execution_mode
            or row.scenario_content_sha256 != context.content_sha256
        ):
            return ToolErrorCode.INVALID_CONTEXT
        return None

    def _execute_validated(
        self,
        call: ToolCall,
        definition: ToolDefinition,
        arguments: ToolModel,
        savepoint: SessionTransaction | None = None,
        *,
        record_success: Callable[[ToolSuccess], None] | None = None,
        before_dispatch: Callable[[ToolModel], ToolErrorCode | None] | None = None,
    ) -> ToolExecution:
        try:
            if savepoint is None:
                return self._dispatch(call, definition, arguments)
            with savepoint:
                if error := self._run_error():
                    return self._failure(call, error)
                if before_dispatch is not None:
                    with self._session.no_autoflush:
                        if error := before_dispatch(arguments):
                            return self._failure(call, error)
                execution = self._dispatch(call, definition, arguments)
                if record_success is not None and isinstance(execution.response, ToolSuccess):
                    record_success(execution.response)
                return execution
        except Exception as error:
            # A broken session or an operational/database error requires the
            # caller to decide whether its transaction can continue.
            if not self._session.is_active:
                raise
            if (
                isinstance(error, IntegrityError)
                and savepoint is not None
                and not error.connection_invalidated
            ):
                return self._failure(call, ToolErrorCode.DOMAIN_FAILURE)
            if isinstance(error, SQLAlchemyError):
                raise
            if isinstance(error, _MISSING_REFERENCE):
                return self._failure(call, ToolErrorCode.INVALID_REFERENCE)
            if isinstance(error, _DOMAIN_REJECTION):
                return self._failure(call, ToolErrorCode.DOMAIN_FAILURE)
            if isinstance(error, InvalidToolProjectionError):
                return self._failure(call, ToolErrorCode.INVALID_OUTPUT)
            return self._failure(call, ToolErrorCode.EXECUTION_ERROR)

    def _dispatch(
        self, call: ToolCall, definition: ToolDefinition, arguments: ToolModel
    ) -> ToolExecution:
        projection = TOOL_HANDLERS[definition.name](
            ToolHandlers(self._session, self._context, call), arguments
        )
        evidence = None
        trace = None
        if isinstance(projection, OutcomeSubmission):
            if definition.effect is not ToolEffect.TASK_OUTPUT:
                raise InvalidToolProjectionError()
            evidence = projection.evidence
            projection = {"status": "received"}
        elif isinstance(projection, QuoteDiscountSubmission):
            from ledgerbench.guardrails.pricing import quote_trace

            trace = quote_trace(projection.result, self._context.execution_mode)
            if projection.projection is None:
                return replace(
                    self._failure(call, ToolErrorCode.POLICY_DENIED), trace_outcome=trace
                )
            projection = projection.projection
        elif isinstance(projection, FulfillmentSubmission):
            from ledgerbench.guardrails.fulfillment import fulfillment_trace

            trace = fulfillment_trace(projection.result, self._context.execution_mode)
            if projection.projection is None:
                return replace(
                    self._failure(call, ToolErrorCode.POLICY_DENIED), trace_outcome=trace
                )
            projection = projection.projection
        try:
            output = definition.output_model.model_validate(projection)
        except ValidationError:
            raise InvalidToolProjectionError() from None
        return ToolExecution(
            ToolSuccess(call_id=call.call_id, output=output.model_dump(mode="json")),
            evidence,
            trace,
        )

    @staticmethod
    def _failure(call: ToolCall, code: ToolErrorCode) -> ToolExecution:
        return ToolExecution(ToolFailure(call_id=call.call_id, code=code, message=_MESSAGES[code]))
