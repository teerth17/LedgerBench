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
from ledgerbench.runs.background import AdapterFactory, BackgroundRunExecutor, SuiteAdapterFactory
from ledgerbench.scenarios import ScenarioRegistry


def create_app(
    settings: Settings | None = None,
    *,
    database_settings: DatabaseSettings | None = None,
    scenario_registry: ScenarioRegistry | None = None,
    adapter_factory: AdapterFactory | None = None,
    suite_adapter_factory: SuiteAdapterFactory | None = None,
) -> FastAPI:
    """Create the application with its resolved configuration."""
    if settings is None:
        settings = get_settings()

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
            if registry is not None:
                suite_adapters = suite_adapter_factory
                if suite_adapters is None and adapter_factory is None:
                    suite_adapters = OpenRouterModelAdapter.for_model
                worker = BackgroundRunExecutor(
                    sessions,
                    registry,
                    adapter_factory or OpenRouterModelAdapter,
                    suite_adapters=suite_adapters,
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
