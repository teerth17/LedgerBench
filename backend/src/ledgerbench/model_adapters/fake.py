"""An offline adapter for deterministic model-turn tests."""

import asyncio
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Final

from pydantic import ValidationError

from ledgerbench.model_adapters.adapter import (
    ModelAdapterError,
    ModelErrorCode,
    require_compatible_response,
    require_supported_request,
)
from ledgerbench.model_adapters.contracts import (
    ModelCapabilities,
    ModelIdentity,
    ModelRequest,
    ModelResponse,
)

OFFLINE_SMOKE_MODEL = "scripted"
_IDENTITY = ModelIdentity(adapter="fake", adapter_version="1.0", model=OFFLINE_SMOKE_MODEL)
_CAPABILITIES = ModelCapabilities(
    tool_calls=True, multiple_tool_calls=True, temperature=True, max_output_tokens=True, seed=True
)


class FakeAdapterExhaustedError(ModelAdapterError):
    def __init__(self) -> None:
        super().__init__(ModelErrorCode.INVALID_REQUEST)
        self.args = ("The fake adapter has no scripted steps remaining.",)


@dataclass(frozen=True, slots=True)
class _ScriptedError:
    code: ModelErrorCode
    retryable: bool


class FakeModelAdapter:
    def __init__(
        self,
        steps: Iterable[ModelResponse | ModelAdapterError],
        *,
        identity: ModelIdentity = _IDENTITY,
        capabilities: ModelCapabilities = _CAPABILITIES,
    ) -> None:
        self._identity: Final = ModelIdentity.model_validate(identity)
        self._capabilities: Final = ModelCapabilities.model_validate(capabilities)
        self._steps = iter(
            tuple(
                _ScriptedError(step.code, step.retryable)
                if isinstance(step, ModelAdapterError)
                else ModelResponse.model_validate(step).model_dump_json()
                for step in steps
            )
        )
        self._requests: list[str] = []

    @property
    def identity(self) -> ModelIdentity:
        return self._identity

    @property
    def capabilities(self) -> ModelCapabilities:
        return self._capabilities

    @property
    def requests(self) -> tuple[ModelRequest, ...]:
        return tuple(ModelRequest.model_validate_json(snapshot) for snapshot in self._requests)

    async def generate(self, request: ModelRequest) -> ModelResponse:
        try:
            snapshot = ModelRequest.model_validate(request)
        except ValidationError:
            raise ModelAdapterError(ModelErrorCode.INVALID_REQUEST) from None
        require_supported_request(snapshot, self.capabilities)
        try:
            async with asyncio.timeout(snapshot.config.timeout_seconds):
                # Propagate cancellation before recording or consuming a turn.
                await asyncio.sleep(0)
        except TimeoutError:
            raise ModelAdapterError(ModelErrorCode.TIMEOUT) from None

        self._requests.append(snapshot.model_dump_json())
        step = next(self._steps, None)
        if step is None:
            raise FakeAdapterExhaustedError()
        if isinstance(step, _ScriptedError):
            raise ModelAdapterError(step.code, retryable=step.retryable)
        response = ModelResponse.model_validate_json(step)
        require_compatible_response(snapshot, response, self.capabilities)
        return response


@asynccontextmanager
async def offline_smoke_adapter(model: str) -> AsyncIterator[FakeModelAdapter]:
    """Run a deterministic no-action trial through the usual evaluator."""
    if model != OFFLINE_SMOKE_MODEL:
        raise ModelAdapterError(ModelErrorCode.INVALID_REQUEST)
    yield FakeModelAdapter(
        (
            ModelResponse(
                response_id="offline-smoke-stop", resolved_model=model, finish_reason="stop"
            ),
        )
    )
