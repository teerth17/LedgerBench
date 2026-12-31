"""FastAPI application factory and ASGI entry point."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from ledgerbench.api.v1.router import router as v1_router
from ledgerbench.core.config import (
    DatabaseSettings,
    Settings,
    get_settings,
    load_database_settings,
)
from ledgerbench.db.engine import create_database_engine
from ledgerbench.db.session import create_session_factory
from ledgerbench.model_adapters import OpenRouterModelAdapter
from ledgerbench.model_adapters.registry import (
    AdapterFactory,
    ModelProviderRegistry,
    ProviderFactory,
)
from ledgerbench.runs.background import BackgroundRunExecutor
from ledgerbench.scenarios import ScenarioRegistry


def create_app(
    settings: Settings | None = None,
    *,
    database_settings: DatabaseSettings | None = None,
    scenario_registry: ScenarioRegistry | None = None,
    adapter_factory: AdapterFactory | None = None,
    suite_adapter_factory: ProviderFactory | None = None,
    provider_registry: ModelProviderRegistry | None = None,
) -> FastAPI:
    """Create the application with its resolved configuration."""
    if settings is None:
        settings = get_settings()
    legacy_factories = adapter_factory is not None or suite_adapter_factory is not None
    if provider_registry is not None and legacy_factories:
        raise ValueError("Configure a provider registry or adapter factories, not both.")

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        db_settings = (
            database_settings if database_settings is not None else load_database_settings()
        )
        engine = create_database_engine(db_settings)
        worker = None
        try:
            application.state.db_engine = engine
            sessions = create_session_factory(engine)
            application.state.session_factory = sessions
            registry = scenario_registry
            if registry is None and settings.scenario_root is not None:
                registry = ScenarioRegistry.from_directory(settings.scenario_root)
            application.state.scenario_registry = registry
            providers = provider_registry
            if providers is None and not legacy_factories:
                providers = ModelProviderRegistry.default()
            application.state.model_provider_registry = providers
            if registry is not None:
                worker = BackgroundRunExecutor(
                    sessions,
                    registry,
                    (adapter_factory or OpenRouterModelAdapter) if legacy_factories else None,
                    suite_adapters=suite_adapter_factory,
                    providers=providers,
                )
            application.state.background_runs = worker
            yield
        finally:
            try:
                if worker is not None:
                    await asyncio.to_thread(worker.close)
            finally:
                engine.dispose()

    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="API for reproducible financial-risk testing of AI agents.",
        lifespan=lifespan,
    )
    application.state.settings = settings
    application.include_router(v1_router, prefix=settings.api_v1_prefix)
    return application


app = create_app()
