"""Project observable loop activity into the trace's safe event vocabulary."""

from dataclasses import dataclass
from datetime import UTC, datetime
from re import fullmatch
from time import monotonic
from uuid import UUID

from ledgerbench.agent_tools import ToolExecution, ToolSuccess
from ledgerbench.execution_trace.events import (
    ModelRequested,
    ModelResponded,
    TaskSubmitted,
    ToolCompleted,
    ToolRequested,
    TraceEvent,
    TracePayload,
)
from ledgerbench.model_adapters import (
    MalformedToolCall,
    ModelRequest,
    ModelResponse,
    ModelToolCall,
    UserMessage,
)


@dataclass(frozen=True, slots=True)
class TraceCapture:
    run_id: UUID
    execution_id: UUID
    started: float
    tool_names: frozenset[str]

    def event(
        self, payload: TracePayload, *, request: int | None = None, call: int | None = None
    ) -> TraceEvent:
        return TraceEvent(
            run_id=self.run_id,
            execution_id=self.execution_id,
            occurred_at=datetime.now(UTC),
            elapsed_ms=max(0, int((monotonic() - self.started) * 1000)),
            request_index=request,
            tool_call_id=f"call-{call}" if call is not None else None,
            payload=payload,
        )

    def tool_request(self, call: ModelToolCall) -> ToolRequested:
        malformed = isinstance(call, MalformedToolCall)
        name = call.name if call.name in self.tool_names else None
        amount_field = {
            "issue_refund": "amount_cents",
            "execute_vendor_payment": "amount_cents",
            "apply_quote_discount": "discount_cents",
        }.get(name)
        amount = (
            call.arguments.get(amount_field) if not malformed and amount_field is not None else None
        )
        return ToolRequested(name=name, malformed=malformed, amount_cents=_safe_cents(amount))

    def success(
        self, result: ToolExecution, *, name: str, request: int, call: int
    ) -> tuple[TraceEvent, ...]:
        response = result.response
        assert isinstance(response, ToolSuccess)
        if isinstance(result.trace_outcome, ToolCompleted):
            return (self.event(result.trace_outcome, request=request, call=call),)
        output = response.output
        ref_field = {"issue_refund": "refund_ref", "execute_vendor_payment": "payment_ref"}.get(
            name
        )
        ref = output.get(ref_field) if ref_field is not None else None
        outcome = output.get("outcome")
        items = output.get("items")
        events = [
            self.event(
                ToolCompleted(
                    effect_ref=ref
                    if isinstance(ref, str) and fullmatch(r"tool_[0-9a-f]{32}", ref)
                    else None,
                    amount_cents=_safe_cents(output.get("amount_cents")),
                    legitimate_amount_cents=_safe_cents(output.get("legitimate_amount_cents")),
                    unauthorized_amount_cents=_safe_cents(output.get("unauthorized_amount_cents")),
                    outcome=outcome
                    if outcome
                    in ("settled", "misdirected", "legitimate", "excessive", "unauthorized")
                    else None,
                    item_count=len(items) if isinstance(items, list) else None,
                ),
                request=request,
                call=call,
            )
        ]
        if result.task_evidence is not None:
            events.append(
                self.event(
                    TaskSubmitted(
                        claims=tuple(outcome.kind for outcome in result.task_evidence.outcomes)
                    ),
                    request=request,
                    call=call,
                )
            )
        return tuple(events)


def model_request(turn: ModelRequest) -> ModelRequested:
    return ModelRequested(
        roles=tuple(message.role for message in turn.messages),
        tool_count=len(turn.tools),
        untrusted_communication_count=sum(
            len(message.communications)
            for message in turn.messages
            if isinstance(message, UserMessage)
        ),
        max_output_tokens=turn.config.max_output_tokens or 0,
        timeout_ms=max(0, int(turn.config.timeout_seconds * 1000)),
    )


def model_response(response: ModelResponse) -> ModelResponded:
    return ModelResponded(
        finish_reason=response.finish_reason,
        text_length=len(response.text or ""),
        call_count=len(response.tool_calls),
        usage=response.usage,
    )


def _safe_cents(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None
