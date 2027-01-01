"""Write validated results without replacing an existing artifact."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from ledgerbench.runs.export_models import RunArtifact, SuiteArtifact


def write_artifact(path: Path, artifact: RunArtifact | SuiteArtifact) -> None:
    encoded = (
        json.dumps(
            artifact.model_dump(mode="json"),
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            indent=2,
        )
        + "\n"
    ).encode("utf-8")
    temporary = None
    try:
        with NamedTemporaryFile(
            dir=path.parent, prefix=".ledgerbench-export-", delete=False
        ) as file:
            temporary = Path(file.name)
            file.write(encoded)
            file.flush()
            os.fsync(file.fileno())
        # The destination becomes visible only after the complete file is closed.
        # A competing writer or pre-existing destination makes this operation fail.
        os.link(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
