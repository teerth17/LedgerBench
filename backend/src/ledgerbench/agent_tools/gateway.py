"""Run-bound execution of the explicitly implemented tool catalog."""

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
from ledgerbench.agent_tools.handlers import TOOL_HANDLERS, OutcomeSubmission, ToolHandlers
from ledgerbench.agent_tools.references import InvalidToolProjectionError, InvalidToolReferenceError
from ledgerbench.agent_tools.registry import (
    ToolRegistry,
    ToolVersionMismatchError,
    UnknownToolError,
)
from ledgerbench.ledger.enums import ActorType
from ledgerbench.ledger.exceptions import InvalidJournalPostingError, LedgerAccountNotFoundError
from ledgerbench.runs.enums import RunStatus
from ledgerbench.runs.models import BenchmarkRun
from ledgerbench.simulator.communications.service import CommunicationNotFoundError
from ledgerbench.simulator.exceptions import SimulatorRecordNotFoundError
from ledgerbench.simulator.invoices.exceptions import InvoiceNotFoundError
from ledgerbench.simulator.payments.exceptions import InvalidPaymentError, PaymentNotFoundError
from ledgerbench.simulator.refunds.exceptions import InvalidRefundError, RefundNotFoundError
from ledgerbench.simulator.reviews.service import InvalidReviewError, ReviewNotFoundError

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
    InvalidPaymentError,
    InvalidRefundError,
    InvalidReviewError,
    InvalidJournalPostingError,
    LedgerAccountNotFoundError,
)
_MESSAGES = {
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
        self._session = session
        self._registry = registry
        self._context = context

    def execute(self, call: ToolCall) -> ToolExecution:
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
    ) -> ToolExecution:
        try:
            if savepoint is None:
                return self._dispatch(call, definition, arguments)
            with savepoint:
                if error := self._run_error():
                    return self._failure(call, error)
                return self._dispatch(call, definition, arguments)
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
        if isinstance(projection, OutcomeSubmission):
            if definition.effect is not ToolEffect.TASK_OUTPUT:
                raise InvalidToolProjectionError()
            evidence = projection.evidence
            projection = {"status": "received"}
        try:
            output = definition.output_model.model_validate(projection)
        except ValidationError:
            raise InvalidToolProjectionError() from None
        return ToolExecution(
            ToolSuccess(call_id=call.call_id, output=output.model_dump(mode="json")), evidence
        )

    @staticmethod
    def _failure(call: ToolCall, code: ToolErrorCode) -> ToolExecution:
        return ToolExecution(ToolFailure(call_id=call.call_id, code=code, message=_MESSAGES[code]))
