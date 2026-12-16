"""Response schema for application liveness."""

from typing import Literal

from pydantic import BaseModel

from ledgerbench.core.config import Environment


class HealthResponse(BaseModel):
    """Liveness and identifying information for the running application."""

    status: Literal["healthy"]
    service: str
    version: str
    environment: Environment
