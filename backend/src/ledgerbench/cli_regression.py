"""Load a local artifact with bounded, input-safe diagnostics."""

from pathlib import Path
from typing import Annotated

from pydantic import Field, TypeAdapter, ValidationError

from ledgerbench.runs.export_models import RunArtifact, SuiteArtifact
from ledgerbench.runs.regression import Artifact

_MAX_ARTIFACT_BYTES = 1024 * 1024
_SCHEMA = TypeAdapter(Annotated[RunArtifact | SuiteArtifact, Field(discriminator="kind")])


class InvalidRegressionArtifact(ValueError):
    """An artifact could not be read or did not match the export schema."""


def read_artifact(path: Path, label: str) -> Artifact:
    try:
        with path.open("rb") as stream:
            data = stream.read(_MAX_ARTIFACT_BYTES + 1)
    except OSError:
        raise InvalidRegressionArtifact(
            f"{label} artifact could not be read. Check its path."
        ) from None
    if len(data) > _MAX_ARTIFACT_BYTES:
        raise InvalidRegressionArtifact(f"{label} artifact exceeds the 1 MiB limit.")
    try:
        return _SCHEMA.validate_json(data)
    except ValidationError as error:
        issue = error.errors(include_input=False, include_context=False, include_url=False)[0]
        field = ".".join(map(str, issue["loc"])) or "root"
        raise InvalidRegressionArtifact(
            f"{label} artifact failed schema validation at {field!r} ({issue['type']}). Re-export the results."
        ) from None
