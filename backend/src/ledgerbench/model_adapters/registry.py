"""Explicit, server-owned provider registrations for benchmark trials."""

from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from functools import partial
from re import fullmatch
from types import MappingProxyType

from pydantic import ValidationError

from ledgerbench.model_adapters.adapter import ModelAdapter, ModelAdapterError, ModelErrorCode
from ledgerbench.model_adapters.contracts import ModelIdentity
from ledgerbench.model_adapters.openrouter import OpenRouterModelAdapter

type AdapterFactory = Callable[[], AbstractAsyncContextManager[ModelAdapter]]
type ProviderFactory = Callable[[str], AbstractAsyncContextManager[ModelAdapter]]


class UnsupportedModelProviderError(ModelAdapterError):
    def __init__(self) -> None:
        super().__init__(ModelErrorCode.INVALID_REQUEST)
        self.args = ("Unsupported model provider.",)


class ModelProviderRegistry:
    """Bind each registered provider to its own exact-model factory."""

    def __init__(self, providers: Mapping[str, ProviderFactory]) -> None:
        snapshot = dict(providers)
        for name, factory in snapshot.items():
            if (
                not isinstance(name, str)
                or not fullmatch(r"[a-z0-9][a-z0-9_.-]{0,99}", name)
                or not callable(factory)
            ):
                raise ValueError("Invalid model provider registration.")
        self._providers = MappingProxyType(snapshot)

    @classmethod
    def default(cls) -> "ModelProviderRegistry":
        return cls({"openrouter": OpenRouterModelAdapter.for_model})

    def resolve(self, provider: str, model: str) -> AdapterFactory:
        factory = self._providers.get(provider)
        if factory is None:
            raise UnsupportedModelProviderError()
        if not model or model != model.strip() or len(model) > 200 or "\x00" in model:
            raise ModelAdapterError(ModelErrorCode.INVALID_REQUEST)
        return partial(self._open, factory, provider, model)

    @staticmethod
    @asynccontextmanager
    async def _open(
        factory: ProviderFactory, provider: str, model: str
    ) -> AsyncIterator[ModelAdapter]:
        async with factory(model) as adapter:
            try:
                identity = ModelIdentity.model_validate(adapter.identity)
            except ValidationError:
                raise ModelAdapterError(ModelErrorCode.INVALID_REQUEST) from None
            if (identity.adapter, identity.model) != (provider, model):
                raise ModelAdapterError(ModelErrorCode.INVALID_REQUEST)
            yield adapter
