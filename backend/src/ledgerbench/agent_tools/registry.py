"""Immutable version selection and schema snapshots for agent tool contracts."""

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from hashlib import sha256
from types import MappingProxyType
from typing import Any

from ledgerbench.agent_tools.catalog import (
    TOOL_DEFINITIONS,
    ToolCategory,
    ToolDefinition,
    ToolEffect,
)
from ledgerbench.agent_tools.contracts import ToolModel

CATALOG_FINGERPRINT_VERSION = "1"
_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
_VERSION = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._+-]{0,63}")


class InvalidToolDefinitionError(ValueError):
    """A registered definition has malformed metadata or schemas."""


class DuplicateToolNameError(ValueError):
    """A tool name occurred more than once in a catalog or selection."""


class UnknownToolError(LookupError):
    """No definition was registered under the requested name."""


class ToolVersionMismatchError(LookupError):
    """The registered version differs from the explicitly requested version."""


def _canonical_json(content: Any) -> str:
    return json.dumps(
        content, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )


@dataclass(frozen=True, slots=True)
class _Entry:
    definition: ToolDefinition
    schema_json: str

    @classmethod
    def from_definition(cls, definition: ToolDefinition) -> "_Entry":
        if type(definition) is not ToolDefinition:
            raise InvalidToolDefinitionError("Expected a ToolDefinition")
        if not isinstance(definition.name, str) or not _NAME.fullmatch(definition.name):
            raise InvalidToolDefinitionError("Expected a lowercase logical tool name")
        if not isinstance(definition.version, str) or not _VERSION.fullmatch(definition.version):
            raise InvalidToolDefinitionError("Expected a short version identifier")
        if (
            not isinstance(definition.description, str)
            or not definition.description.strip()
            or "\x00" in definition.description
        ):
            raise InvalidToolDefinitionError("Expected a nonblank tool description")
        if not isinstance(definition.category, ToolCategory) or not isinstance(
            definition.effect, ToolEffect
        ):
            raise InvalidToolDefinitionError("Expected a ToolCategory and ToolEffect")
        if any(
            not isinstance(model, type) or not issubclass(model, ToolModel)
            for model in (definition.input_model, definition.output_model)
        ):
            raise InvalidToolDefinitionError("Tool inputs and outputs must be ToolModel classes")
        copied = replace(definition)
        try:
            schema = copied.json_schema()
            for key in ("input_schema", "output_schema"):
                if (
                    schema[key].get("type") != "object"
                    or schema[key].get("additionalProperties") is not False
                ):
                    raise InvalidToolDefinitionError(
                        "Expected tool schemas with closed object roots"
                    )
            canonical = _canonical_json(schema)
            canonical.encode("utf-8")
        except InvalidToolDefinitionError:
            raise
        except Exception as error:
            raise InvalidToolDefinitionError(
                f"Could not export schemas for tool {copied.name!r}"
            ) from error
        return cls(copied, canonical)


@dataclass(frozen=True, slots=True)
class _CatalogSnapshot:
    entries: Mapping[str, _Entry]
    canonical_json: str
    fingerprint: str

    @classmethod
    def from_entries(cls, entries: Mapping[str, _Entry]) -> "_CatalogSnapshot":
        ordered = dict(sorted(entries.items()))
        # The entries are already canonical JSON objects. Array order is the sorted name order.
        canonical = "[" + ",".join(entry.schema_json for entry in ordered.values()) + "]"
        return cls(
            MappingProxyType(ordered), canonical, sha256(canonical.encode("utf-8")).hexdigest()
        )


@dataclass(frozen=True, slots=True, init=False)
class ToolRegistry:
    """Read-only catalog selecting one explicit version per tool name."""

    _snapshot: _CatalogSnapshot = field(repr=False)

    def __init__(self, definitions: Iterable[ToolDefinition]) -> None:
        entries: dict[str, _Entry] = {}
        for definition in definitions:
            entry = _Entry.from_definition(definition)
            name = entry.definition.name
            if name in entries:
                raise DuplicateToolNameError(f"Duplicate tool name {name!r}")
            entries[name] = entry
        object.__setattr__(self, "_snapshot", _CatalogSnapshot.from_entries(entries))

    @classmethod
    def default(cls) -> "ToolRegistry":
        """Snapshot the versioned Phase 5.1 tool definitions."""
        return cls(TOOL_DEFINITIONS)

    @property
    def fingerprint(self) -> str:
        """Lowercase SHA-256 of the canonical full catalog."""
        return self._snapshot.fingerprint

    def _lookup(self, name: str) -> _Entry:
        try:
            return self._snapshot.entries[name]
        except KeyError:
            raise UnknownToolError(f"Unknown tool {name!r}") from None

    def get(self, name: str, *, version: str | None = None) -> ToolDefinition:
        """Return the exact named definition after optional version verification."""
        definition = self._lookup(name).definition
        if version is not None and version != definition.version:
            raise ToolVersionMismatchError(
                f"Tool {name!r} has version {definition.version!r}, requested {version!r}"
            )
        return replace(definition)

    def is_available(self, name: str, *, version: str | None = None) -> bool:
        entry = self._snapshot.entries.get(name)
        return entry is not None and (version is None or version == entry.definition.version)

    def list_tools(
        self, *, category: ToolCategory | None = None, effect: ToolEffect | None = None
    ) -> tuple[ToolDefinition, ...]:
        """List independent definition values in name order, applying both filters."""
        return tuple(
            replace(entry.definition)
            for entry in self._snapshot.entries.values()
            if (category is None or entry.definition.category == category)
            and (effect is None or entry.definition.effect == effect)
        )

    def subset(self, names: Iterable[str]) -> "ToolRegistry":
        """Build a capability catalog using only the explicitly selected names."""
        entries = {}
        for name in names:
            if name in entries:
                raise DuplicateToolNameError(f"Duplicate tool name {name!r}")
            entries[name] = self._lookup(name)
        result = object.__new__(type(self))
        object.__setattr__(result, "_snapshot", _CatalogSnapshot.from_entries(entries))
        return result

    def export_catalog_json(self) -> str:
        """Return the canonical full catalog used to calculate the fingerprint."""
        return self._snapshot.canonical_json

    def export_catalog(self) -> list[dict[str, Any]]:
        """Return fresh full-catalog objects, including output schemas."""
        return json.loads(self.export_catalog_json())

    def export_model_tools(self) -> list[dict[str, Any]]:
        """Return only model-facing names, descriptions, and input schemas."""
        return [
            {key: entry[key] for key in ("name", "description", "input_schema")}
            for entry in self.export_catalog()
        ]

    def export_model_tools_json(self) -> str:
        """Serialize the model-facing projection deterministically."""
        return _canonical_json(self.export_model_tools())
