"""Load and index versioned local scenario definitions."""

import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from types import MappingProxyType

from pydantic import ValidationError

from ledgerbench.scenarios._yaml import MAX_FILE_BYTES, MAX_SCENARIO_FILES, parse_scenario_yaml
from ledgerbench.scenarios.errors import (
    DuplicateScenarioError,
    ScenarioDiscoveryError,
    ScenarioNotFoundError,
    ScenarioReadError,
    ScenarioValidationError,
    ScenarioValidationIssue,
)
from ledgerbench.scenarios.schemas import ScenarioDefinition, _ScenarioFieldError

CANONICALIZATION_VERSION = "1"
_SUFFIXES = (".yaml", ".yml")
_FIELD_NAME = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]{0,49}")


def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _scenario_root(path: str | Path) -> Path:
    root = Path(path)
    if not root.is_absolute():
        raise ScenarioDiscoveryError(root, "scenario root must be an absolute path")
    if root.drive.startswith("\\\\"):
        raise ScenarioDiscoveryError(root, "network and device roots are unsupported")
    if "\x00" in str(root) or ".." in root.parts:
        raise ScenarioDiscoveryError(root, "scenario root path is invalid")
    try:
        info = root.lstat()
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise ScenarioDiscoveryError(root, "scenario root must be a real directory")
        return root.resolve(strict=True)
    except OSError:
        raise ScenarioDiscoveryError(
            root, "scenario root does not exist or is inaccessible"
        ) from None


def _relative_file(root: Path, path: str | Path) -> Path:
    candidate = Path(path)
    if candidate.is_absolute():
        try:
            candidate = candidate.relative_to(root)
        except ValueError:
            raise ScenarioDiscoveryError(Path(path), "scenario path is outside the root") from None
    if candidate.anchor or ".." in candidate.parts:
        raise ScenarioDiscoveryError(root / candidate, "scenario path must stay within the root")
    if "\x00" in str(candidate) or (
        os.name == "nt"
        and any(":" in part or part.endswith((".", " ")) for part in candidate.parts)
    ):
        raise ScenarioDiscoveryError(root / candidate, "scenario path has ambiguous components")
    if candidate.suffix.lower() not in _SUFFIXES:
        raise ScenarioDiscoveryError(root / candidate, "expected a .yaml or .yml scenario file")
    return candidate


def _checked_path(root: Path, relative: Path, *, directory: bool = False) -> os.stat_result:
    """Check each component without following a symlink or Windows reparse point."""
    current = root
    target = root / relative
    try:
        for part in relative.parts:
            info = current.lstat()
            if _is_link(info) or not stat.S_ISDIR(info.st_mode):
                raise ScenarioDiscoveryError(target, "scenario directory is linked or invalid")
            current /= part
        info = current.lstat()
        if _is_link(info):
            raise ScenarioDiscoveryError(target, "linked scenario paths are unsupported")
        if not current.resolve(strict=True).is_relative_to(root):
            raise ScenarioDiscoveryError(target, "scenario path is outside the root")
    except OSError:
        error_type = ScenarioDiscoveryError if directory else ScenarioReadError
        raise error_type(target, "scenario path does not exist or is inaccessible") from None
    if directory and not stat.S_ISDIR(info.st_mode):
        raise ScenarioDiscoveryError(target, "expected a scenario directory")
    if not directory and not stat.S_ISREG(info.st_mode):
        raise ScenarioReadError(target, "expected a regular scenario file")
    return info


def _discover(root: Path) -> tuple[Path, ...]:
    directories = [Path()]
    files = []
    while directories:
        relative = directories.pop()
        directory = root / relative
        _checked_path(root, relative, directory=True)
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    child = relative / entry.name
                    is_scenario = child.suffix.lower() in _SUFFIXES
                    info = entry.stat(follow_symlinks=False)
                    if _is_link(info):
                        if is_scenario:
                            raise ScenarioDiscoveryError(
                                root / child, "linked scenario paths are unsupported"
                            )
                    elif stat.S_ISDIR(info.st_mode):
                        directories.append(child)
                    elif is_scenario:
                        if not stat.S_ISREG(info.st_mode):
                            raise ScenarioDiscoveryError(
                                root / child, "expected a regular scenario file"
                            )
                        files.append(child)
                        if len(files) > MAX_SCENARIO_FILES:
                            raise ScenarioDiscoveryError(
                                root, f"scenario file limit exceeded ({MAX_SCENARIO_FILES})"
                            )
        except OSError:
            raise ScenarioDiscoveryError(directory, "could not scan scenario directory") from None
    return tuple(sorted(files, key=Path.as_posix))


def _read(root: Path, relative: Path) -> bytes:
    source = root / relative
    before = _checked_path(root, relative)
    if before.st_size > MAX_FILE_BYTES:
        raise ScenarioReadError(source, f"scenario byte limit exceeded ({MAX_FILE_BYTES})")
    flags = os.O_RDONLY
    for name in ("O_BINARY", "O_NOFOLLOW", "O_NONBLOCK"):
        flags |= getattr(os, name, 0)
    try:
        with os.fdopen(os.open(source, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            current = _checked_path(root, relative)
            if not os.path.samestat(before, opened) or not os.path.samestat(current, opened):
                raise ScenarioReadError(source, "scenario file changed while opening")
            raw = stream.read(MAX_FILE_BYTES + 1)
    except OSError:
        raise ScenarioReadError(source, "could not read scenario file") from None
    if len(raw) > MAX_FILE_BYTES:
        raise ScenarioReadError(source, f"scenario byte limit exceeded ({MAX_FILE_BYTES})")
    return raw


def _validation_issue(error: dict) -> ScenarioValidationIssue:
    field_path = "$"
    for item in error["loc"]:
        if isinstance(item, int):
            field_path += f"[{item}]"
        elif _FIELD_NAME.fullmatch(item):
            field_path += f".{item}"
        else:
            field_path += ".<field>"
    graph_error = error.get("ctx", {}).get("error")
    if isinstance(graph_error, _ScenarioFieldError):
        field_path += f".{graph_error.field_path}"
    return ScenarioValidationIssue(field_path, error["type"])


@dataclass(frozen=True, slots=True, init=False)
class LoadedScenario:
    """Source metadata and a defensive snapshot of the validated scenario."""

    source_path: Path
    content_sha256: str
    source_sha256: str
    _canonical_json: bytes = field(repr=False)

    def __init__(self, definition: ScenarioDefinition, source_path: Path, raw: bytes) -> None:
        try:
            canonical = json.dumps(
                definition.model_dump(mode="json", warnings="error"),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            ).encode("utf-8")
        except (ValueError, UnicodeError):
            raise ScenarioValidationError(
                source_path, (ScenarioValidationIssue("$", "invalid_canonical_json"),)
            ) from None
        object.__setattr__(self, "source_path", source_path)
        object.__setattr__(self, "content_sha256", sha256(canonical).hexdigest())
        object.__setattr__(self, "source_sha256", sha256(raw).hexdigest())
        object.__setattr__(self, "_canonical_json", canonical)

    @property
    def definition(self) -> ScenarioDefinition:
        """Return a fresh typed definition without sharing mutable state."""
        return ScenarioDefinition.model_validate_json(self._canonical_json)


def _load(root: Path, relative: Path) -> tuple[LoadedScenario, tuple[str, str]]:
    source = root / relative
    raw = _read(root, relative)
    parsed = parse_scenario_yaml(raw, source)
    try:
        definition = ScenarioDefinition.model_validate(parsed)
    except ValidationError as error:
        raise ScenarioValidationError(
            source,
            tuple(
                _validation_issue(issue)
                for issue in error.errors(include_input=False, include_url=False)
            ),
        ) from None
    return LoadedScenario(definition, source, raw), (
        definition.metadata.key,
        definition.metadata.version,
    )


def load_scenario(path: str | Path, *, root: str | Path) -> LoadedScenario:
    """Load one file by a path relative to, or absolute within, an explicit root."""
    configured_root = Path(root)
    directory = _scenario_root(configured_root)
    candidate = Path(path)
    if candidate.is_absolute() and candidate.is_relative_to(configured_root):
        candidate = candidate.relative_to(configured_root)
    loaded, _ = _load(directory, _relative_file(directory, candidate))
    return loaded


@dataclass(frozen=True, slots=True, init=False)
class ScenarioRegistry:
    """Read-only index by exact scenario identity, in relative source path order."""

    root: Path
    _scenarios: Mapping[tuple[str, str], LoadedScenario] = field(repr=False)

    def __init__(self, root: str | Path) -> None:
        directory = _scenario_root(root)
        scenarios = {}
        for relative in _discover(directory):
            loaded, identity = _load(directory, relative)
            if identity in scenarios:
                raise DuplicateScenarioError(
                    loaded.source_path, scenarios[identity].source_path, identity
                )
            scenarios[identity] = loaded
        object.__setattr__(self, "root", directory)
        object.__setattr__(self, "_scenarios", MappingProxyType(scenarios))

    @classmethod
    def from_directory(cls, root: str | Path) -> "ScenarioRegistry":
        return cls(root)

    def get(self, key: str, version: str) -> LoadedScenario:
        try:
            return self._scenarios[key, version]
        except KeyError:
            raise ScenarioNotFoundError(self.root, key, version) from None

    def list_scenarios(self) -> tuple[LoadedScenario, ...]:
        return tuple(self._scenarios.values())

    def list_versions(self, key: str) -> tuple[str, ...]:
        return tuple(
            sorted(version for registered, version in self._scenarios if registered == key)
        )
