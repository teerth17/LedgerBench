"""Diagnostics for local scenario loading."""

from dataclasses import dataclass
from pathlib import Path


class ScenarioLoadError(ValueError):
    """A scenario source or registry request could not be used."""

    def __init__(self, source_path: Path, message: str) -> None:
        self.source_path = source_path
        super().__init__(f"{str(source_path)!r}: {message}")


class ScenarioDiscoveryError(ScenarioLoadError):
    """The configured root or a discovered path was invalid."""


class ScenarioReadError(ScenarioLoadError):
    """A scenario file could not be read within the input bounds."""


class ScenarioParseError(ScenarioLoadError):
    """The source was not in the supported YAML subset."""

    def __init__(
        self, source_path: Path, message: str, line: int | None = None, column: int | None = None
    ) -> None:
        self.line = line
        self.column = column
        self.field_path = "$"
        location = f" (line {line}, column {column})" if line is not None else ""
        super().__init__(source_path, f"{self.field_path}{location}: {message}")


@dataclass(frozen=True, slots=True)
class ScenarioValidationIssue:
    field_path: str
    code: str


class ScenarioValidationError(ScenarioLoadError):
    """Parsed input did not satisfy the scenario definition contract."""

    def __init__(self, source_path: Path, issues: tuple[ScenarioValidationIssue, ...]) -> None:
        self.issues = issues
        details = "; ".join(f"{issue.field_path} ({issue.code})" for issue in issues[:10])
        if len(issues) > 10:
            details += f"; {len(issues) - 10} more"
        super().__init__(source_path, details)


class DuplicateScenarioError(ScenarioLoadError):
    """Two files declare the same exact scenario key and version."""

    def __init__(
        self, source_path: Path, first_source_path: Path, identity: tuple[str, str]
    ) -> None:
        self.first_source_path = first_source_path
        self.identity = identity
        super().__init__(
            source_path,
            f"$.metadata: duplicate scenario identity also in {str(first_source_path)!r}",
        )


class ScenarioNotFoundError(ScenarioLoadError):
    """An exact key and version were not registered."""

    def __init__(self, root: Path, key: str, version: str) -> None:
        self.identity = (key, version)
        super().__init__(root, "$.metadata: no scenario has the requested key and version")
