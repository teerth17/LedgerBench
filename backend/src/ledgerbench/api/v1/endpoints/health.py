"""Application liveness endpoint."""

from fastapi import APIRouter, Request

from ledgerbench.api.v1.schemas.health import HealthResponse
from ledgerbench.core.config import Settings

router = APIRouter(tags=["Health"])


@router.get("/health", response_model=HealthResponse)
async def get_health(request: Request) -> HealthResponse:
    """Report that the LedgerBench application can respond to requests."""
    settings: Settings = request.app.state.settings
    return HealthResponse(
        status="healthy",
        service=settings.service_name,
        version=settings.app_version,
        environment=settings.environment,
    )
