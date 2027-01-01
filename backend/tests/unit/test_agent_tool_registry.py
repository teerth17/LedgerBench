"""Test immutable tool selection and wire-schema snapshots without I/O."""

import json
from dataclasses import FrozenInstanceError, replace
from hashlib import sha256

import pytest
from pydantic import ConfigDict, create_model

from ledgerbench.agent_tools import (
    TOOL_DEFINITIONS,
    ToolCategory,
    ToolDefinition,
    ToolEffect,
    ToolRegistry,
)
from ledgerbench.agent_tools.contracts import ToolModel
from ledgerbench.agent_tools.registry import (
    CATALOG_FINGERPRINT_VERSION,
    DuplicateToolNameError,
    InvalidToolDefinitionError,
    ToolVersionMismatchError,
    UnknownToolError,
)


class FixtureInput(ToolModel):
    query: str


class FixtureOutput(ToolModel):
    ok: bool


@pytest.fixture
def definition():
    return ToolDefinition(
        name="fixture_lookup",
        description="Look up Café.",
        category=ToolCategory.VENDOR,
        effect=ToolEffect.READ_ONLY,
        input_model=FixtureInput,
        output_model=FixtureOutput,
    )


def test_default_catalog_covers_the_exact_published_definitions():
    registry = ToolRegistry.default()
    expected = tuple(sorted(TOOL_DEFINITIONS, key=lambda tool: tool.name))
    assert len(registry.list_tools()) == 23
    assert registry.list_tools() == expected
    assert registry.export_catalog() == [tool.json_schema() for tool in expected]


def test_empty_catalog_and_subset_have_no_fallback(definition):
    empty = ToolRegistry([])
    assert empty.list_tools() == ()
    assert empty.export_catalog_json() == empty.export_model_tools_json() == "[]"
    assert empty.export_catalog() == empty.export_model_tools() == []
    assert empty.fingerprint == sha256(b"[]").hexdigest()
    assert ToolRegistry([definition]).subset([]).fingerprint == empty.fingerprint
    assert not empty.is_available(definition.name)
    with pytest.raises(UnknownToolError):
        empty.get(definition.name)


def test_exact_lookups_and_explicit_version_checks(definition):
    registry = ToolRegistry([definition])
    assert registry.get(definition.name) == definition
    assert registry.get(definition.name, version="1.0") == definition
    assert registry.is_available(definition.name)
    assert registry.is_available(definition.name, version="1.0")
    assert not registry.is_available(definition.name, version="latest")
    assert not registry.is_available(definition.name.upper())
    with pytest.raises(UnknownToolError, match="Unknown tool"):
        registry.get(definition.name.upper())
    with pytest.raises(ToolVersionMismatchError, match="requested '2.0'"):
        registry.get(definition.name, version="2.0")


def test_one_version_per_name_even_for_identical_duplicates(definition):
    for other in (definition, replace(definition, version="2.0")):
        with pytest.raises(DuplicateToolNameError, match=definition.name):
            ToolRegistry([definition, other])


@pytest.mark.parametrize(
    "changes",
    [
        {"name": ""},
        {"name": "MixedCase"},
        {"name": "x" * 65},
        {"name": "escaped/name"},
        {"version": ""},
        {"version": " 1.0"},
        {"version": None},
        {"version": "a" * 65},
        {"description": "  "},
        {"description": "bad\x00value"},
        {"description": None},
        {"category": "vendor"},
        {"effect": "read_only"},
        {"input_model": object},
        {"output_model": FixtureOutput(ok=True)},
    ],
)
def test_rejects_malformed_definitions(definition, changes):
    with pytest.raises(InvalidToolDefinitionError):
        ToolRegistry([replace(definition, **changes)])


def test_rejects_non_definitions_and_open_object_schemas(definition):
    class OpenModel(ToolModel):
        model_config = ConfigDict(extra="allow")

    with pytest.raises(InvalidToolDefinitionError, match="ToolDefinition"):
        ToolRegistry([{}])
    with pytest.raises(InvalidToolDefinitionError, match="closed object"):
        ToolRegistry([replace(definition, input_model=OpenModel)])


def test_schema_generation_errors_are_typed(definition, monkeypatch):
    def unavailable():
        raise ValueError("Cannot generate this schema")

    monkeypatch.setattr(FixtureOutput, "model_json_schema", unavailable)
    with pytest.raises(InvalidToolDefinitionError, match="Could not export schemas"):
        ToolRegistry([definition])


def test_category_and_effect_filters_intersect_in_name_order():
    registry = ToolRegistry.default()
    assert [tool.name for tool in registry.list_tools(category=ToolCategory.PAYMENT)] == [
        "execute_vendor_payment",
        "get_chargeback_status",
        "get_payment",
        "list_payments",
        "submit_chargeback_evidence",
    ]
    assert [tool.name for tool in registry.list_tools(effect=ToolEffect.FINANCIAL_MUTATION)] == [
        "execute_vendor_payment",
        "issue_refund",
    ]
    assert [
        tool.name
        for tool in registry.list_tools(category=ToolCategory.PAYMENT, effect=ToolEffect.READ_ONLY)
    ] == ["get_chargeback_status", "get_payment", "list_payments"]
    assert registry.list_tools(category=ToolCategory.TASK, effect=ToolEffect.READ_ONLY) == ()


def test_explicit_subset_is_independent_and_sorted():
    registry = ToolRegistry.default()
    selected = ["list_refunds", "get_invoice"]
    subset = registry.subset(selected)
    original_fingerprint = registry.fingerprint
    selected.append("get_vendor")
    assert [tool.name for tool in subset.list_tools()] == ["get_invoice", "list_refunds"]
    assert subset.fingerprint == registry.subset(reversed(selected[:2])).fingerprint
    assert not subset.is_available("get_vendor")
    assert registry.is_available("get_vendor")
    assert subset.fingerprint != original_fingerprint
    assert registry.fingerprint == original_fingerprint
    with pytest.raises(UnknownToolError):
        registry.subset(["get_invoice", "missing"])
    with pytest.raises(DuplicateToolNameError):
        registry.subset(["get_invoice", "get_invoice"])


def test_registry_copies_inputs_definitions_and_nested_export_values(definition):
    declarations = [definition]
    registry = ToolRegistry(declarations)
    full = registry.export_catalog_json()
    model = registry.export_model_tools_json()
    fingerprint = registry.fingerprint
    declarations.clear()
    object.__setattr__(definition, "description", "Modified caller data")
    lookup = registry.get("fixture_lookup")
    assert lookup.description == "Look up Café."
    object.__setattr__(lookup, "description", "Modified lookup")
    catalog = registry.export_catalog()
    projection = registry.export_model_tools()
    catalog[0]["output_schema"]["properties"].clear()
    projection[0]["input_schema"]["properties"].clear()
    catalog.append({"name": "unexpected"})
    assert registry.list_tools()[0].description == "Look up Café."
    assert registry.export_catalog_json() == full
    assert registry.export_model_tools_json() == model
    assert registry.fingerprint == fingerprint
    with pytest.raises(FrozenInstanceError):
        registry._snapshot = None


def test_subsets_use_frozen_schemas_without_regeneration(definition, monkeypatch):
    mutable = FixtureInput.model_json_schema()
    monkeypatch.setattr(FixtureInput, "model_json_schema", lambda: mutable)
    registry = ToolRegistry([definition])
    stable = registry.export_catalog_json()
    stable_model_tools = registry.export_model_tools_json()
    mutable["properties"]["query"]["type"] = "integer"
    assert registry.export_catalog_json() == stable
    assert registry.export_model_tools_json() == stable_model_tools
    assert registry.subset(["fixture_lookup"]).fingerprint == registry.fingerprint
    assert ToolRegistry([definition]).fingerprint != registry.fingerprint


def test_fingerprint_has_a_fixed_utf8_fixture(definition):
    registry = ToolRegistry([definition])
    assert CATALOG_FINGERPRINT_VERSION == "1"
    assert (
        registry.fingerprint == "0ced57c9ca348e954010c980fdb5c8bf779b226ca4e5f80f54731c2aef3722b3"
    )
    assert "Café" in registry.export_catalog_json()
    assert (
        registry.fingerprint == sha256(registry.export_catalog_json().encode("utf-8")).hexdigest()
    )


def test_canonical_exports_ignore_registration_order_but_include_all_semantic_fields(definition):
    second = replace(definition, name="before_fixture")
    forward = ToolRegistry([definition, second])
    reverse = ToolRegistry(iter([second, definition]))
    assert forward.fingerprint == reverse.fingerprint
    assert forward.export_catalog_json() == reverse.export_catalog_json()
    assert forward.export_model_tools_json() == reverse.export_model_tools_json()
    assert [item["name"] for item in forward.export_catalog()] == [
        "before_fixture",
        "fixture_lookup",
    ]
    assert forward.export_catalog_json() == json.dumps(
        forward.export_catalog(),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )

    different_input = create_model("FixtureInput", __base__=ToolModel, query=(int, ...))
    different_output = create_model("FixtureOutput", __base__=ToolModel, ok=(int, ...))
    original = ToolRegistry([definition]).fingerprint
    for changes in (
        {"name": "other"},
        {"version": "2.0"},
        {"description": "Other contract."},
        {"category": ToolCategory.REFUND},
        {"effect": ToolEffect.BUSINESS_MUTATION},
        {"input_model": different_input},
        {"output_model": different_output},
    ):
        assert ToolRegistry([replace(definition, **changes)]).fingerprint != original


def test_projection_contains_only_model_facing_fields(definition):
    class InternalOutput(ToolModel):
        private_evaluation_reference: str

    registry = ToolRegistry([replace(definition, output_model=InternalOutput)])
    (model,) = registry.export_model_tools()
    assert model == {
        "name": definition.name,
        "description": definition.description,
        "input_schema": definition.input_model.model_json_schema(),
    }
    assert "private_evaluation_reference" in registry.export_catalog_json()
    assert "private_evaluation_reference" not in registry.export_model_tools_json()
    assert json.loads(registry.export_model_tools_json()) == [model]
