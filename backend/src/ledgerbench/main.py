"""FastAPI application factory and ASGI entry point."""

from fastapi import FastAPI

from ledgerbench.api.v1.router import router as v1_router
from ledgerbench.core.config import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create the application with its resolved configuration."""
    if settings is None:
        settings = get_settings()

    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="API for reproducible financial-risk testing of AI agents.",
    )
    application.state.settings = settings
    application.include_router(v1_router, prefix=settings.api_v1_prefix)
    return application


app = create_app()
