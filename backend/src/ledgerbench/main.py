"""FastAPI application factory and ASGI entry point."""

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


def create_app(
    settings: Settings | None = None,
    *,
    database_settings: DatabaseSettings | None = None,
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
        try:
            application.state.db_engine = engine
            application.state.session_factory = create_session_factory(engine)
            yield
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
