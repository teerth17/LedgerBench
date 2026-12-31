"""Validate benchmark bindings before any run state is written."""

from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session
from support.scenario_definitions import scenario

from ledgerbench.agent_execution import AgentLimits
from ledgerbench.agent_tools import ToolRegistry
from ledgerbench.agent_tools.gateway import GatewayConfigurationError
from ledgerbench.model_adapters import (
    FakeModelAdapter,
    GenerationConfig,
    ModelCapabilities,
    ModelErrorCode,
)
from ledgerbench.model_adapters.adapter import ModelAdapterError
from ledgerbench.runs.schemas import BenchmarkRunCreate
from ledgerbench.runs.trials import BenchmarkTrialCreate, BenchmarkTrialService, TrialBindingError
from ledgerbench.scenarios import LoadedScenario, ScenarioDefinition


@pytest.fixture
def configuration():
    definition = ScenarioDefinition.model_validate(scenario())
    loaded = LoadedScenario(definition, Path("scenario.yaml"), b"test source")
    request = BenchmarkTrialCreate(
        run=BenchmarkRunCreate(
            scenario_key=definition.metadata.key,
            scenario_version=definition.metadata.version,
            model_provider="fake",
            model_name="scripted",
            execution_mode="protected",
        ),
        generation=GenerationConfig(seed=42),
    )
    return loaded, request


@pytest.mark.parametrize("seed", [True, 1.5, "2", -1, 2**31])
def test_seed_rejects_invalid_types_and_bounds(seed):
    with pytest.raises(ValidationError):
        GenerationConfig(seed=seed)


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"scenario_version": "9.1.1"}, TrialBindingError),
        ({"model_name": "another-model"}, TrialBindingError),
    ],
)
def test_mismatched_binding_has_no_database_or_provider_effect(configuration, change, error):
    loaded, request = configuration
    request = request.model_copy(update={"run": request.run.model_copy(update=change)})
    session = Mock(spec=Session)
    adapter = FakeModelAdapter([])
    with pytest.raises(error):
        BenchmarkTrialService(session).create(
            request, scenario=loaded, adapter=adapter, registry=ToolRegistry.default()
        )
    assert not session.mock_calls and not adapter.requests


def test_revalidates_mutated_copy_of_limits_before_persistence(configuration):
    loaded, request = configuration
    limits = AgentLimits().model_copy(update={"max_tool_calls": -1})
    session = Mock(spec=Session)
    with pytest.raises(ValidationError):
        BenchmarkTrialService(session).create(
            request.model_copy(update={"limits": limits}),
            scenario=loaded,
            adapter=FakeModelAdapter([]),
            registry=ToolRegistry.default(),
        )
    assert not session.mock_calls


def test_rejects_unsupported_seed_and_catalog_without_provider_generation(configuration):
    loaded, request = configuration
    session = Mock(spec=Session)
    registry = ToolRegistry.default()
    adapter = FakeModelAdapter(
        [], capabilities=ModelCapabilities(tool_calls=True, max_output_tokens=True)
    )
    manager = BenchmarkTrialService(session)
    with pytest.raises(ModelAdapterError) as unsupported:
        manager.create(request, scenario=loaded, adapter=adapter, registry=registry)
    assert unsupported.value.code is ModelErrorCode.UNSUPPORTED_CAPABILITY

    alternate = ToolRegistry(
        [replace(registry.get("get_invoice"), description="Alternate contract")]
    )
    with pytest.raises(GatewayConfigurationError):
        manager.create(request, scenario=loaded, adapter=adapter, registry=alternate)
    assert not session.mock_calls and not adapter.requests
