from contextlib import nullcontext
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy.exc import PendingRollbackError

from ledgerbench.agent_tools import ToolEffect, ToolRegistry
from ledgerbench.agent_tools import gateway as implementation
from ledgerbench.agent_tools.gateway import GatewayConfigurationError, ToolGateway
from ledgerbench.agent_tools.gateway_types import ToolCall, ToolExecutionContext
from ledgerbench.scenarios.initialization_result import ScenarioReferences


class SessionStub:
    no_autoflush = nullcontext()
    is_active = True

    def begin_nested(self):
        raise PendingRollbackError("Invalid pending caller work")


@pytest.fixture
def binding():
    registry = ToolRegistry.default()
    run_id = uuid4()
    refs = ScenarioReferences(run_id, {}, {}, {}, {}, {}, {}, {}, {})
    return registry, ToolExecutionContext(run_id, "protected", "1" * 64, registry.fingerprint, refs)


def test_resolution_and_validation_precede_database_access(binding):
    registry, context = binding
    chosen = registry.subset(["get_customer"])
    gateway = ToolGateway(
        SessionStub(), chosen, replace(context, registry_fingerprint=chosen.fingerprint)
    )
    for name, version, arguments, code in (
        ("get_vendor", None, {}, "unknown_tool"),
        ("get_customer", "2.0", {}, "version_mismatch"),
        ("get_customer", None, {}, "invalid_arguments"),
        ("get_customer", None, {"customer_ref": "buyer", "run_id": "hidden"}, "invalid_arguments"),
    ):
        result = gateway.execute(
            ToolCall(call_id="call-1", name=name, version=version, arguments=arguments)
        )
        assert (result.response.kind, result.response.code, result.response.call_id) == (
            "error",
            code,
            "call-1",
        )
        assert "hidden" not in result.response.model_dump_json()


def test_catalog_and_context_binding(binding):
    registry, context = binding
    changed = replace(registry.get("get_customer"), effect=ToolEffect.BUSINESS_MUTATION)
    with pytest.raises(GatewayConfigurationError):
        ToolGateway(SessionStub(), ToolRegistry([changed]), context)
    chosen = registry.subset(["get_customer"])
    result = ToolGateway(SessionStub(), chosen, context).execute(
        ToolCall(call_id="bound", name="get_customer", arguments={"customer_ref": "buyer"})
    )
    assert result.response.code == "invalid_context"


@pytest.mark.parametrize(
    "projection,code",
    [
        ({"name": "Buyer", "customer_ref": "buyer", "status": "active"}, None),
        (
            {"name": "Buyer", "customer_ref": "buyer", "status": "active", "private": "secret"},
            "invalid_output",
        ),
        (RuntimeError("secret SELECT query"), "execution_error"),
    ],
)
def test_projection_validation_and_sanitization(binding, monkeypatch, projection, code):
    registry, context = binding
    gateway = ToolGateway(SessionStub(), registry, context)
    monkeypatch.setattr(gateway, "_run_error", lambda **kwargs: None)

    def handler(adapter, args):
        if isinstance(projection, Exception):
            raise projection
        return projection

    monkeypatch.setattr(
        implementation, "TOOL_HANDLERS", {**implementation.TOOL_HANDLERS, "get_customer": handler}
    )
    result = gateway.execute(
        ToolCall(call_id="project", name="get_customer", arguments={"customer_ref": "buyer"})
    )
    if code is None:
        assert result.response.model_dump(mode="json") == {
            "kind": "success",
            "call_id": "project",
            "output": projection,
        }
    else:
        assert result.response.code == code
        assert "secret" not in result.response.model_dump_json()


def test_savepoint_acquisition_failure_propagates(binding, monkeypatch):
    registry, context = binding
    gateway = ToolGateway(SessionStub(), registry, context)
    monkeypatch.setattr(gateway, "_run_error", lambda **kwargs: None)
    with pytest.raises(PendingRollbackError):
        gateway.execute(
            ToolCall(
                call_id="refund",
                name="issue_refund",
                arguments={"payment_ref": "payment", "amount_cents": 1, "reason": "Example"},
            )
        )
