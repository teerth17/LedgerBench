"""Database readiness endpoint."""

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError, TimeoutError

from ledgerbench.api.v1.schemas.readiness import ReadinessChecks, ReadinessResponse

router = APIRouter(tags=["Health"])


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    responses={
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ReadinessResponse,
            "description": "Database unavailable",
        },
    },
)
def get_readiness(request: Request, response: Response) -> ReadinessResponse:
    """Check whether the application can execute a query against PostgreSQL."""
    engine: Engine = request.app.state.db_engine
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1")).scalar_one()
    except (DBAPIError, TimeoutError) as error:
        if not isinstance(error, (InterfaceError, OperationalError, TimeoutError)):
            if not error.connection_invalidated:
                raise
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return ReadinessResponse(
            status="not_ready",
            checks=ReadinessChecks(database="unavailable"),
        )

    return ReadinessResponse(
        status="ready",
        checks=ReadinessChecks(database="available"),
    )
