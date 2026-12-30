"""Versioned fingerprints and validated success projections."""

from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from json import dumps
from re import fullmatch
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ledgerbench.agent_tools.catalog import ToolDefinition
    from ledgerbench.agent_tools.contracts import ToolModel
    from ledgerbench.agent_tools.gateway_types import ToolExecution

FINGERPRINT_VERSION = 1
MAX_RESULT_BYTES = 2048
EFFECT_FIELDS = MappingProxyType(
    {
        "execute_vendor_payment": "payment_ref",
        "issue_refund": "refund_ref",
    }
)


class IdempotencyStatus(StrEnum):
    REVIEW_REQUIRED = "review_required"
    POLICY_DENIED = "policy_denied"
    EXECUTED = "executed"
    REPLAYED = "replayed"
    CONFLICT = "conflict"
    KEY_REQUIRED = "key_required"
    INVALID_KEY = "invalid_key"
    UNSUPPORTED_OPERATION = "unsupported_operation"
    EXECUTION_FAILED = "execution_failed"


@dataclass(frozen=True, slots=True)
class IdempotentExecution:
    status: IdempotencyStatus
    execution: "ToolExecution"

    def __post_init__(self) -> None:
        success = self.status in (IdempotencyStatus.EXECUTED, IdempotencyStatus.REPLAYED)
        if not isinstance(self.status, IdempotencyStatus) or success != (
            self.execution.response.kind == "success"
        ):
            raise ValueError("Idempotency status does not match its tool response")


def _canonical_json(value: dict) -> bytes:
    return dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("ascii")


def key_digest(key: str) -> str:
    """Digest an exact opaque command key, with no trimming or normalization."""
    if not isinstance(key, str) or not fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,127}", key):
        raise ValueError("Expected a stable idempotency key")
    return sha256(key.encode("ascii")).hexdigest()


def request_fingerprint(tool: "ToolDefinition", arguments: "ToolModel") -> str:
    return sha256(
        _canonical_json(
            {
                "fingerprint_version": FINGERPRINT_VERSION,
                "operation": tool.name,
                "tool_version": tool.version,
                "arguments": arguments.model_dump(mode="json"),
            }
        )
    ).hexdigest()


def success_output(tool: "ToolDefinition", output: dict) -> dict:
    """Allow only the versioned public receipt of a supported financial operation."""
    result = tool.output_model.model_validate(output).model_dump(mode="json")
    reference = result[EFFECT_FIELDS[tool.name]]
    if (
        not fullmatch(r"tool_[0-9a-f]{32}", reference)
        or len(_canonical_json(result)) > MAX_RESULT_BYTES
    ):
        raise ValueError("Invalid idempotency receipt")
    return result
