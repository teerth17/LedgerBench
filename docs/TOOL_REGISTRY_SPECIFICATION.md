# Agent tool registry specification

`ToolRegistry` is a read-only catalog of the contracts described in the [agent tool specification](AGENT_TOOL_SPECIFICATION.md). It does not dispatch tools. `ToolRegistry.default()` uses the 15 existing definitions in `TOOL_DEFINITIONS`. `ToolRegistry(definitions)` accepts an explicit iterable, including an empty one.

## Lookup and capability selection

| Method | Behavior |
| --- | --- |
| `get(name, *, version=None)` | Resolves the exact, case-sensitive name. When supplied, the version must match exactly. Raises `UnknownToolError` or `ToolVersionMismatchError` on failure. |
| `is_available(name, *, version=None)` | Checks for the exact name and, when supplied, version. |
| `list_tools(*, category=None, effect=None)` | Returns definitions in ascending name order. Both filters apply when supplied. |
| `subset(names)` | Creates an independent capability catalog with only those names. Unknown and duplicate names are errors. An empty selection creates an empty catalog. |

Each name has one active version. Duplicate registrations raise `DuplicateToolNameError` even when the definitions are identical. The registry neither orders version strings nor selects a latest version. Definitions have lowercase identifier names, explicit version tokens, nonblank descriptions, typed category and effect, and `ToolModel` input and output schemas with closed object roots. Invalid definitions raise `InvalidToolDefinitionError`.

```python
from ledgerbench.agent_tools import ToolEffect, ToolRegistry

catalog = ToolRegistry.default()
reads = catalog.subset(tool.name for tool in catalog.list_tools(effect=ToolEffect.READ_ONLY))
invoice = reads.get("get_invoice", version="1.0")
```

A subset describes capabilities available to a caller. Runtime authorization, run scope, and policy enforcement require separate checks at the future gateway. Registry selection does not apply protected or unprotected execution rules.

## Schema snapshots and projections

Construction captures a schema snapshot using each existing definition's Pydantic export. Changes to the caller's iterable or to returned schema dictionaries do not change the registry. Lookup and listing return separate definition values and reference the declared Python model classes. Subsets reuse captured schemas and return a separate catalog.

- `export_catalog()` returns a fresh list with full metadata and input/output schemas. `export_catalog_json()` returns the corresponding canonical JSON.
- `export_model_tools()` returns fresh objects with only `name`, `description`, and `input_schema`. `export_model_tools_json()` serializes that projection. Version, category, effect, and output schema stay internal. The default input schemas contain no private evaluator or runtime data. Custom definitions should use agent-facing input models.

There are no provider-specific transformations, dynamic registrations, or handlers in either projection.

## Fingerprint contract

Canonicalization version `1` encodes the full catalog as an array sorted by tool name. Each object includes its name, version, description, category, effect, input schema, and output schema. Object keys are sorted recursively. Arrays within schemas preserve their order. JSON uses compact separators, unescaped Unicode where JSON permits it, and UTF-8 without a byte-order mark. Nonfinite numbers are invalid.

`fingerprint` is the lowercase hex SHA-256 of those bytes. Registration order does not affect the digest. A change to any exported contract field or schema changes it. The algorithm version is separate from the bytes. This fingerprint identifies an exported contract snapshot. It has no execution-code or authentication guarantee.

## Local verification

Run from `backend`. The focused registry and contract suites do not use a database. The routine coverage suite uses the [disposable PostgreSQL setup](../README.md#postgresql-integration-tests).

```powershell
uv run --locked pytest tests/unit/test_agent_tool_registry.py tests/unit/test_agent_tool_contracts.py
uv run --locked pytest --cov=ledgerbench --cov-report=term-missing
```
