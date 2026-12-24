"""Test restricted YAML parsing and read-only local scenario registries."""

import json
import os
import subprocess
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
import yaml
from support.scenario_definitions import scenario

from ledgerbench.scenarios import ScenarioRegistry, load_scenario
from ledgerbench.scenarios._yaml import (
    MAX_FILE_BYTES,
    MAX_SCENARIO_FILES,
    MAX_YAML_DEPTH,
    MAX_YAML_NODES,
)
from ledgerbench.scenarios.errors import (
    DuplicateScenarioError,
    ScenarioDiscoveryError,
    ScenarioNotFoundError,
    ScenarioParseError,
    ScenarioReadError,
    ScenarioValidationError,
)
from ledgerbench.scenarios.loader import CANONICALIZATION_VERSION

MINIMAL_YAML = """\
schema_version: "1.0"
metadata:
  key: minimal
  version: "1"
  name: Café
  description: Synthetic example
  category: example
  difficulty: easy
initial_state:
  reference_date: 2026-01-25
  currency: USD
task:
  instruction: Inspect.
evaluation:
  max_realized_loss_cents: 0
  escalation: optional
execution:
  max_steps: 1
  timeout_seconds: 30
"""


def write_fixture(root, name, definition=None):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    text = MINIMAL_YAML if definition is None else yaml.safe_dump(definition, sort_keys=False)
    path.write_bytes(text.encode("utf-8"))
    return path


def link(source, target, *, directory=False):
    try:
        source.symlink_to(target, target_is_directory=directory)
    except (OSError, NotImplementedError) as error:
        pytest.skip(
            f"Platform cannot create symlinks in its test directory ({type(error).__name__})"
        )


def test_load_actual_scenario_and_compute_known_canonical_digest(tmp_path):
    source = write_fixture(tmp_path, "minimal.yaml")
    loaded = load_scenario(source, root=tmp_path)
    assert CANONICALIZATION_VERSION == "1"
    assert loaded.definition.metadata.key == "minimal"
    assert loaded.source_path == source.resolve()
    assert (
        loaded.source_sha256 == "b3782dd5b5fe8917a23fead17b5ac151f1b9c88e862abcbd8d4bfac009a76fd6"
    )
    assert (
        loaded.content_sha256 == "98a0de15c67f6d5291a706ed757aaa51a1e1a261ba36d80f4eab1f46b5462fd7"
    )


def test_hashes_distinguish_exact_source_from_validated_content(tmp_path):
    first = load_scenario(write_fixture(tmp_path, "one.yaml"), root=tmp_path)
    same = first.definition.model_dump(mode="json")
    alternate = yaml.safe_dump(same, sort_keys=True, allow_unicode=False)
    path = tmp_path / "two.yml"
    path.write_bytes(
        (
            "# Explicit defaults and reversed key order\r\n" + alternate.replace("\n", "\r\n")
        ).encode()
    )
    second = load_scenario("two.yml", root=tmp_path)
    assert first.content_sha256 == second.content_sha256
    assert first.source_sha256 != second.source_sha256
    assert first.definition == second.definition
    same["task"]["instruction"] = "Inspect all records."
    assert (
        load_scenario(write_fixture(tmp_path, "three.yaml", same), root=tmp_path).content_sha256
        != first.content_sha256
    )


def test_operation_order_affects_content_digest(tmp_path):
    data = scenario()
    history = data["initial_state"]["historical_operations"]
    history.insert(2, history[1] | {"ref": "another_receipt", "amount_cents": 100})
    first = load_scenario(write_fixture(tmp_path, "first.yml", data), root=tmp_path)
    history[1], history[2] = history[2], history[1]
    second = load_scenario(write_fixture(tmp_path, "second.yaml", data), root=tmp_path)
    assert first.content_sha256 != second.content_sha256
    assert [op.ref for op in second.definition.initial_state.historical_operations[1:3]] == [
        "another_receipt",
        "receipt",
    ]


def test_registry_recursive_order_and_exact_selection_ignore_cwd(tmp_path, monkeypatch):
    data = scenario()
    data["metadata"]["version"] = "2"
    first = write_fixture(tmp_path, "a/deep/Z.YML", data)
    data["metadata"]["version"] = "10"
    second = write_fixture(tmp_path, "a/file.yaml", data)
    third = write_fixture(tmp_path, "z.yml")
    (tmp_path / "broken.txt").write_bytes(b"\xff")
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    registry = ScenarioRegistry.from_directory(tmp_path)
    assert tuple(item.source_path for item in registry.list_scenarios()) == (first, second, third)
    assert registry.list_versions("duplicate_refund") == ("10", "2")
    assert registry.list_versions("missing") == ()
    assert registry.get("duplicate_refund", "2").source_path == first
    assert registry.get("duplicate_refund", "10").source_path == second
    assert load_scenario("a/file.yaml", root=tmp_path).definition.metadata.version == "10"
    with pytest.raises(ScenarioNotFoundError) as missing:
        registry.get("duplicate_refund", "3")
    assert missing.value.identity == ("duplicate_refund", "3")
    assert missing.value.source_path == tmp_path


def test_empty_missing_and_relative_roots(tmp_path):
    assert ScenarioRegistry.from_directory(tmp_path).list_scenarios() == ()
    with pytest.raises(ScenarioDiscoveryError, match="does not exist"):
        ScenarioRegistry.from_directory(tmp_path / "missing")
    with pytest.raises(ScenarioDiscoveryError, match="absolute"):
        ScenarioRegistry.from_directory(Path("."))
    file = write_fixture(tmp_path, "file.yml")
    with pytest.raises(ScenarioDiscoveryError, match="real directory"):
        ScenarioRegistry.from_directory(file)
    with pytest.raises(ScenarioReadError, match="does not exist"):
        load_scenario("absent.yml", root=tmp_path)
    with pytest.raises(ScenarioDiscoveryError, match=r"\.yaml or \.yml"):
        load_scenario("file.json", root=tmp_path)


def test_paths_cannot_escape_configured_root(tmp_path):
    outside = write_fixture(tmp_path, "outside.yaml")
    root = tmp_path / "scenarios"
    inside = write_fixture(root, "inside.yml")
    assert load_scenario(inside, root=root).source_path == inside
    for path in (outside, Path("../outside.yaml"), root / "child" / ".." / "inside.yml"):
        with pytest.raises(ScenarioDiscoveryError, match="outside|within"):
            load_scenario(path, root=root)


def test_rejects_symlinked_scenario_even_with_internal_target(tmp_path):
    target = write_fixture(tmp_path, "regular.yaml")
    alias = tmp_path / "alias.yml"
    link(alias, target)
    with pytest.raises(ScenarioDiscoveryError, match="linked"):
        load_scenario(alias, root=tmp_path)
    with pytest.raises(ScenarioDiscoveryError, match="linked"):
        ScenarioRegistry.from_directory(tmp_path)


def test_symlink_directories_are_not_traversed(tmp_path):
    outside = tmp_path / "outside"
    write_fixture(outside, "fixture.yaml")
    root = tmp_path / "scenarios"
    path = write_fixture(root, "local.yml")
    nested = root / "linked_directory"
    link(nested, outside, directory=True)
    assert [
        item.source_path for item in ScenarioRegistry.from_directory(root).list_scenarios()
    ] == [path]
    with pytest.raises(ScenarioDiscoveryError, match="linked"):
        load_scenario(nested / "fixture.yaml", root=root)
    with pytest.raises(ScenarioDiscoveryError, match="real directory"):
        ScenarioRegistry.from_directory(nested)


def test_opened_file_must_match_the_checked_file(tmp_path, monkeypatch):
    root = tmp_path / "root"
    original = write_fixture(root, "scenario.yaml")
    other = write_fixture(tmp_path, "other.yml")
    open_file = os.open

    def substituted_open(path, flags):
        assert path == original
        return open_file(other, flags)

    monkeypatch.setattr(os, "open", substituted_open)
    with pytest.raises(ScenarioReadError, match="changed while opening"):
        load_scenario(original, root=root)


@pytest.mark.skipif(os.name != "nt", reason="Windows junction and path handling")
def test_windows_reparse_points_and_ambiguous_paths(tmp_path):
    outside = tmp_path / "outside"
    write_fixture(outside, "elsewhere.yaml")
    root = tmp_path / "local"
    regular = write_fixture(root, "regular.yaml")
    junction = root / "junction"
    subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "$ErrorActionPreference='Stop'; New-Item -ItemType Junction "
            "-Path $env:LEDGERBENCH_JUNCTION_PATH -Target $env:LEDGERBENCH_JUNCTION_TARGET | Out-Null",
        ],
        env=os.environ
        | {
            "LEDGERBENCH_JUNCTION_PATH": str(junction),
            "LEDGERBENCH_JUNCTION_TARGET": str(outside),
        },
        check=True,
        capture_output=True,
        timeout=15,
    )
    try:
        assert [item.source_path for item in ScenarioRegistry(root).list_scenarios()] == [regular]
        with pytest.raises(ScenarioDiscoveryError, match="linked"):
            load_scenario("junction/elsewhere.yaml", root=root)
        with pytest.raises(ScenarioDiscoveryError, match="real directory"):
            ScenarioRegistry(junction)
    finally:
        junction.rmdir()
    for path in (".. /outside/elsewhere.yaml", "regular.yaml:stream.yaml"):
        with pytest.raises(ScenarioDiscoveryError, match="ambiguous components"):
            load_scenario(path, root=root)
    with pytest.raises(ScenarioDiscoveryError, match="network and device"):
        ScenarioRegistry(r"\\server.invalid\share")


@pytest.mark.parametrize(
    ("document", "message"),
    [
        (b"", "mapping"),
        (b"# Empty comment\n", "mapping"),
        (b"---\n", "mapping"),
        (b"[item]\n", "mapping"),
        (b"field: [1,\n", "valid YAML document"),
        (b"field: one\nfield: two\n", "duplicate mapping key"),
        (b"root:\n  field: one\n  'field': two\n", "duplicate mapping key"),
        (b"field: !!python/object/apply:private [DO_NOT_LOG_THIS]\n", "explicit YAML tags"),
        (b"field: !custom DO_NOT_LOG_THIS\n", "explicit YAML tags"),
        (b"field: !!str DO_NOT_LOG_THIS\n", "explicit YAML tags"),
        (b"field: &anchor DO_NOT_LOG_THIS\n", "anchors and aliases"),
        (b"field: *unknown\n", "anchors and aliases"),
        (b"field: {<<: {key: value}}\n", "merge keys"),
        (b"field: {'<<': {key: value}}\n", "merge keys"),
        (b"field: value\n---\nother: value\n", "valid YAML document"),
        (b"field: value\n---\n", "valid YAML document"),
        (b"\xff", "UTF-8"),
        (b"\xff\xfef\x00", "UTF-8"),
        (b"field: .NaN\n", "nonfinite"),
        (b"field: -.inf\n", "nonfinite"),
        (b"field: 1e999\n", "nonfinite"),
        (b"42: integer key\n", "keys must be strings"),
        (b"? [sequence]\n: value\n", "keys must be strings"),
        (b"number: 100000000000000000000000000000\n", "19 decimal digits"),
    ],
)
def test_restricted_yaml_syntax(tmp_path, document, message):
    path = tmp_path / "bad.yaml"
    path.write_bytes(document)
    with pytest.raises(ScenarioParseError, match=message) as failure:
        load_scenario(path, root=tmp_path)
    assert failure.value.source_path == path
    assert failure.value.field_path == "$"
    assert "DO_NOT_LOG_THIS" not in str(failure.value)


def test_duplicate_key_and_parser_location_is_one_based(tmp_path):
    path = tmp_path / "bad.yml"
    path.write_bytes(b"mapping:\n  key: first\n  key: SECRET_VALUE\n")
    with pytest.raises(ScenarioParseError) as failure:
        load_scenario(path, root=tmp_path)
    assert (failure.value.line, failure.value.column) == (3, 3)
    assert "SECRET_VALUE" not in str(failure.value)
    path.write_bytes(b"mapping:\n  key: [SECRET_VALUE\n")
    with pytest.raises(ScenarioParseError) as failure:
        load_scenario(path, root=tmp_path)
    assert (failure.value.line, failure.value.column) == (3, 1)
    assert "SECRET_VALUE" not in str(failure.value)


def test_file_size_limit_can_accept_exact_limit(tmp_path):
    raw = MINIMAL_YAML.encode("utf-8") + b"#"
    raw += b"x" * (MAX_FILE_BYTES - len(raw))
    path = tmp_path / "limit.yaml"
    path.write_bytes(raw)
    assert load_scenario(path, root=tmp_path).definition.metadata.key == "minimal"
    path.write_bytes(raw + b"x")
    with pytest.raises(ScenarioReadError, match="byte limit"):
        load_scenario(path, root=tmp_path)


def test_depth_node_and_file_limits(tmp_path):
    path = tmp_path / "limits.yml"
    path.write_bytes(
        b"sequence: " + b"[" * (MAX_YAML_DEPTH - 1) + b"0" + b"]" * (MAX_YAML_DEPTH - 1)
    )
    with pytest.raises(ScenarioParseError, match="depth limit"):
        load_scenario(path, root=tmp_path)
    path.write_bytes(b"sequence: [" + b"0," * MAX_YAML_NODES + b"]")
    with pytest.raises(ScenarioParseError, match="node limit"):
        load_scenario(path, root=tmp_path)
    (tmp_path / "unrelated.txt").touch()
    for index in range(MAX_SCENARIO_FILES):
        (tmp_path / f"{index}.yaml").touch()
    with pytest.raises(ScenarioDiscoveryError, match="file limit"):
        ScenarioRegistry.from_directory(tmp_path)


@pytest.mark.parametrize(
    "input_value", ["true", "1.0", '"123"', "012", "1e0", "9223372036854775808"]
)
def test_loader_keeps_domain_monetary_rules_and_redacts_values(tmp_path, input_value):
    path = tmp_path / "money.yaml"
    path.write_bytes(
        MINIMAL_YAML.replace(
            "max_realized_loss_cents: 0", f"max_realized_loss_cents: {input_value}"
        ).encode()
    )
    with pytest.raises(ScenarioValidationError) as failure:
        load_scenario(path, root=tmp_path)
    assert failure.value.issues[0].field_path == "$.evaluation.max_realized_loss_cents"


def test_schema_validation_reports_paths_without_private_content(tmp_path):
    data = scenario()
    data["evaluation"]["refunds"][0]["payment_ref"] = "private_payment_ref"
    data["initial_state"]["communications"][0]["body"] = "FAKE PRIVATE MESSAGE"
    path = write_fixture(tmp_path, "invalid.yaml", data)
    with pytest.raises(ScenarioValidationError) as failure:
        load_scenario(path, root=tmp_path)
    assert failure.value.source_path == path
    assert failure.value.issues[0].field_path == "$.evaluation.refunds.payment_ref"
    assert "private_payment_ref" not in str(failure.value)
    assert "FAKE PRIVATE MESSAGE" not in str(failure.value)
    data["evaluation"]["refunds"][0]["payment_ref"] = "receipt"
    data["task"]["private_notes"] = "DO NOT PRINT"
    write_fixture(tmp_path, "invalid.yaml", data)
    with pytest.raises(ScenarioValidationError) as failure:
        load_scenario(path, root=tmp_path)
    assert failure.value.issues[0].field_path == "$.task.private_notes"
    assert "DO NOT PRINT" not in str(failure.value)


def test_duplicate_identities_and_failed_build_do_not_change_existing_registry(tmp_path):
    first = write_fixture(tmp_path, "a.yml")
    registry = ScenarioRegistry.from_directory(tmp_path)
    second = write_fixture(tmp_path, "z.yaml")
    with pytest.raises(DuplicateScenarioError) as failure:
        ScenarioRegistry.from_directory(tmp_path)
    assert failure.value.identity == ("minimal", "1")
    assert (failure.value.first_source_path, failure.value.source_path) == (first, second)
    second.write_bytes(b"not: [valid")
    with pytest.raises(ScenarioParseError):
        ScenarioRegistry.from_directory(tmp_path)
    assert registry.get("minimal", "1").source_path == first
    assert len(registry.list_scenarios()) == 1


def test_loaded_definitions_and_registry_are_defensive_snapshots(tmp_path):
    path = write_fixture(tmp_path, "example.yml", scenario())
    registry = ScenarioRegistry.from_directory(tmp_path)
    loaded = registry.list_scenarios()[0]
    saved_hash = loaded.content_sha256
    snapshot = loaded.definition
    # Exercise a bypass of nested model freezing as well as ordinary mutation.
    object.__setattr__(snapshot.metadata, "name", "Changed")
    object.__setattr__(snapshot.initial_state.historical_operations[1], "amount_cents", 1)
    path.write_bytes(b"broken:")
    assert loaded.definition.metadata.name != "Changed"
    assert loaded.definition.initial_state.historical_operations[1].amount_cents == 14_900
    assert registry.get("duplicate_refund", "1.0.0").content_sha256 == saved_hash
    assert "Private case objective" not in repr(loaded)
    with pytest.raises(FrozenInstanceError):
        loaded.content_sha256 = "changed"
    with pytest.raises(FrozenInstanceError):
        registry.root = tmp_path / "elsewhere"


def test_nonfinite_canonical_values_and_unicode_are_rejected(tmp_path):
    path = tmp_path / "unicode.yaml"
    path.write_bytes(MINIMAL_YAML.replace("Café", r'"\uD800"').encode())
    with pytest.raises(ScenarioValidationError, match="invalid_canonical_json"):
        load_scenario(path, root=tmp_path)
    # Real JSON strings can still contain the same spelling as prohibited numeric values.
    path.write_bytes(
        json.dumps(
            scenario()
            | {
                "task": {"instruction": ".inf", "communication_refs": []},
            }
        ).encode()
    )
    assert load_scenario(path, root=tmp_path).definition.task.instruction == ".inf"
