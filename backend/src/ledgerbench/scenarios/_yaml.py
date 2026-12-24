"""Restricted YAML composition and construction for scenario definitions."""

import math
import re
from pathlib import Path

import yaml
from yaml.error import Mark
from yaml.events import AliasEvent
from yaml.nodes import MappingNode, ScalarNode

from ledgerbench.scenarios.errors import ScenarioParseError

MAX_FILE_BYTES = 1024 * 1024
MAX_YAML_DEPTH = 32
MAX_YAML_NODES = 50_000
MAX_SCENARIO_FILES = 1_000
_TAG = "tag:yaml.org,2002:"


class _UnsupportedYaml(ValueError):
    def __init__(self, message: str, mark: Mark) -> None:
        self.mark = mark
        super().__init__(message)


class _ScenarioYamlLoader(yaml.SafeLoader):
    # Use only the scalar resolvers declared below. Dates remain ordinary strings.
    yaml_implicit_resolvers = {}

    def __init__(self, text: str) -> None:
        super().__init__(text)
        self._depth = 0
        self._node_count = 0

    def compose_node(self, parent, index):
        event = self.peek_event()
        mark = event.start_mark
        if isinstance(event, AliasEvent) or getattr(event, "anchor", None) is not None:
            raise _UnsupportedYaml("anchors and aliases are unsupported", mark)
        if getattr(event, "tag", None) is not None:
            raise _UnsupportedYaml("explicit YAML tags are unsupported", mark)
        self._node_count += 1
        if self._node_count > MAX_YAML_NODES:
            raise _UnsupportedYaml(f"YAML node limit exceeded ({MAX_YAML_NODES})", mark)
        if self._depth >= MAX_YAML_DEPTH:
            raise _UnsupportedYaml(f"YAML depth limit exceeded ({MAX_YAML_DEPTH})", mark)
        self._depth += 1
        try:
            return super().compose_node(parent, index)
        finally:
            self._depth -= 1

    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            if not isinstance(key_node, ScalarNode) or key_node.tag != _TAG + "str":
                raise _UnsupportedYaml("mapping keys must be strings", key_node.start_mark)
            key = key_node.value
            if key == "<<":
                raise _UnsupportedYaml("mapping merge keys are unsupported", key_node.start_mark)
            if key in result:
                raise _UnsupportedYaml("duplicate mapping key", key_node.start_mark)
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def _construct_int(loader, node: ScalarNode) -> int:
    if len(node.value.removeprefix("-")) > 19:
        raise _UnsupportedYaml("integer scalar exceeds 19 decimal digits", node.start_mark)
    return int(node.value)


def _construct_float(loader, node: ScalarNode) -> float:
    number = loader.construct_yaml_float(node)
    if not math.isfinite(number):
        raise _UnsupportedYaml("nonfinite numeric scalars are unsupported", node.start_mark)
    return number


_ScenarioYamlLoader.add_implicit_resolver(_TAG + "null", re.compile(r"^(?:null)?\Z"), ["n", ""])
_ScenarioYamlLoader.add_implicit_resolver(
    _TAG + "bool", re.compile(r"^(?:true|false)\Z"), ["t", "f"]
)
_ScenarioYamlLoader.add_implicit_resolver(
    _TAG + "int", re.compile(r"^-?(?:0|[1-9][0-9]*)\Z"), list("-0123456789")
)
_ScenarioYamlLoader.add_implicit_resolver(
    _TAG + "float",
    re.compile(
        r"^(?:-?(?:0|[1-9][0-9]*)(?:\.[0-9]+(?:[eE][+-]?[0-9]+)?|[eE][+-]?[0-9]+)"
        r"|[+-]?\.(?:inf|nan))\Z",
        re.IGNORECASE,
    ),
    list("+-0123456789."),
)
_ScenarioYamlLoader.add_constructor(_TAG + "int", _construct_int)
_ScenarioYamlLoader.add_constructor(_TAG + "float", _construct_float)


def _parse_error(source: Path, message: str, mark: Mark | None) -> ScenarioParseError:
    if mark is None:
        return ScenarioParseError(source, message)
    return ScenarioParseError(source, message, mark.line + 1, mark.column + 1)


def parse_scenario_yaml(raw: bytes, source: Path) -> dict:
    loader = None
    try:
        loader = _ScenarioYamlLoader(raw.decode("utf-8"))
        node = loader.get_single_node()
        if not isinstance(node, MappingNode):
            raise ScenarioParseError(source, "expected one nonempty YAML mapping document")
        return loader.construct_document(node)
    except UnicodeDecodeError:
        raise ScenarioParseError(source, "expected UTF-8 input") from None
    except _UnsupportedYaml as error:
        raise _parse_error(source, str(error), error.mark) from None
    except yaml.YAMLError as error:
        raise _parse_error(
            source, "expected one valid YAML document", getattr(error, "problem_mark", None)
        ) from None
    finally:
        if loader is not None:
            loader.dispose()
