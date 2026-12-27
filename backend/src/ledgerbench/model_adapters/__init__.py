"""Provider-independent model inference contracts and offline test adapter."""

from ledgerbench.model_adapters.adapter import (
    ModelAdapter,
    ModelAdapterError,
    ModelErrorCode,
    require_compatible_response,
    require_supported_request,
)
from ledgerbench.model_adapters.contracts import (
    AssistantMessage,
    FinishReason,
    GenerationConfig,
    MalformedToolCall,
    ModelCapabilities,
    ModelIdentity,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ModelTool,
    ModelToolCall,
    ModelUsage,
    StructuredToolCall,
    SystemMessage,
    ToolMessage,
    UserMessage,
)
from ledgerbench.model_adapters.fake import FakeAdapterExhaustedError, FakeModelAdapter

__all__ = [
    "AssistantMessage",
    "FakeAdapterExhaustedError",
    "FakeModelAdapter",
    "FinishReason",
    "GenerationConfig",
    "MalformedToolCall",
    "ModelAdapter",
    "ModelAdapterError",
    "ModelCapabilities",
    "ModelErrorCode",
    "ModelIdentity",
    "ModelMessage",
    "ModelRequest",
    "ModelResponse",
    "ModelTool",
    "ModelToolCall",
    "ModelUsage",
    "StructuredToolCall",
    "SystemMessage",
    "ToolMessage",
    "UserMessage",
    "require_compatible_response",
    "require_supported_request",
]
