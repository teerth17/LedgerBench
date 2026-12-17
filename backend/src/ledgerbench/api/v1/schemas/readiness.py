"""Response schema for application readiness."""

from typing import Literal

from pydantic import BaseModel


class ReadinessChecks(BaseModel):
    database: Literal["available", "unavailable"]


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: ReadinessChecks
