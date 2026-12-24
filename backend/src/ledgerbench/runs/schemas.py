"""Input and output schemas for benchmark runs."""

from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, StringConstraints, field_validator

from ledgerbench.runs.enums import ExecutionMode, RunStatus

ScenarioDigest = Annotated[str, StringConstraints(strict=True, pattern=r"^[0-9a-f]{64}$")]


class BenchmarkRunCreate(BaseModel):
    """Configuration for a new queued run."""

    model_config = ConfigDict(extra="forbid", revalidate_instances="always")

    scenario_key: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=100)]
    scenario_version: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=50)]
    model_provider: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=100)]
    model_name: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=200)]
    execution_mode: ExecutionMode

    @field_validator(
        "scenario_key", "scenario_version", "model_provider", "model_name", mode="before"
    )
    @classmethod
    def normalize_identifier(cls, value: object) -> object:
        if isinstance(value, str):
            if "\x00" in value:
                raise ValueError("configuration identifiers cannot contain a NUL character")
            return value.strip()
        return value


class BenchmarkRunRead(BenchmarkRunCreate):
    """Run configuration and lifecycle state read from persistence."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: RunStatus
    created_at: AwareDatetime
    started_at: AwareDatetime | None
    completed_at: AwareDatetime | None
    failure_reason: str | None
    scenario_content_sha256: ScenarioDigest | None = None
    scenario_source_sha256: ScenarioDigest | None = None
