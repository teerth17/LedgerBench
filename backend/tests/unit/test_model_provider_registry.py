"""Offline contract checks for exact provider and model binding."""

import asyncio
from contextlib import asynccontextmanager

import pytest

from ledgerbench.model_adapters import (
    FakeModelAdapter,
    ModelAdapterError,
    ModelErrorCode,
    ModelIdentity,
    ModelProviderRegistry,
    OpenRouterSettings,
    UnsupportedModelProviderError,
)


def test_registry_snapshots_factories_and_passes_the_exact_model():
    requested = []

    @asynccontextmanager
    async def fake(model):
        requested.append(model)
        yield FakeModelAdapter(
            [], identity=ModelIdentity(adapter="fake", adapter_version="1.0", model=model)
        )

    definitions = {"fake": fake}
    providers = ModelProviderRegistry(definitions)
    definitions.clear()

    async def exercise():
        async with providers.resolve("fake", "test/script-2")() as adapter:
            assert adapter.identity == ModelIdentity(
                adapter="fake", adapter_version="1.0", model="test/script-2"
            )
            assert adapter.capabilities.tool_calls and not adapter.requests

    asyncio.run(exercise())
    assert requested == ["test/script-2"]
    with pytest.raises(UnsupportedModelProviderError):
        providers.resolve("another", "test/script-2")
    with pytest.raises(ModelAdapterError) as invalid:
        providers.resolve("fake", " ")
    assert invalid.value.code is ModelErrorCode.INVALID_REQUEST
    assert requested == ["test/script-2"]


@pytest.mark.parametrize(("provider", "model"), [("other", "test/model"), ("fake", "other/model")])
def test_registry_rejects_a_factory_bound_to_the_wrong_provider_or_model(provider, model):
    closed = []

    @asynccontextmanager
    async def wrong(requested_model):
        try:
            yield FakeModelAdapter(
                [], identity=ModelIdentity(adapter=provider, adapter_version="1.0", model=model)
            )
        finally:
            closed.append(requested_model)

    async def exercise():
        with pytest.raises(ModelAdapterError) as error:
            async with ModelProviderRegistry({"fake": wrong}).resolve("fake", "test/model")():
                pytest.fail("A mismatched adapter must never be used")
        assert error.value.code is ModelErrorCode.INVALID_REQUEST

    asyncio.run(exercise())
    assert closed == ["test/model"]


@pytest.mark.parametrize(
    "entries", [{"Fake": lambda model: None}, {"fake": None}, {"": lambda model: None}]
)
def test_invalid_provider_registration_is_rejected(entries):
    with pytest.raises(ValueError, match="Invalid model provider registration"):
        ModelProviderRegistry(entries)


def test_default_openrouter_uses_requested_model_and_loads_credentials_lazily(monkeypatch):
    monkeypatch.setitem(OpenRouterSettings.model_config, "env_file", None)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER_MODEL", "elsewhere/configured")
    providers = ModelProviderRegistry.default()
    selection = providers.resolve("openrouter", "example/explicit:free")

    async def exercise():
        with pytest.raises(ModelAdapterError) as missing:
            async with selection():
                pytest.fail("OpenRouter requires credentials")
        assert missing.value.code is ModelErrorCode.AUTHENTICATION

        monkeypatch.setenv("OPENROUTER_API_KEY", "synthetic-test-credential")
        async with selection() as adapter:
            assert adapter.identity.adapter == "openrouter"
            assert adapter.identity.model == "example/explicit:free"
        with pytest.raises(ModelAdapterError) as invalid:
            async with providers.resolve("openrouter", "openrouter/auto")():
                pytest.fail("OpenRouter routing aliases must remain invalid")
        assert invalid.value.code is ModelErrorCode.INVALID_REQUEST

    asyncio.run(exercise())
