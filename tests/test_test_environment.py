"""The test-environment block (test-environment-provisioning 1.1, 1.2, seam 4.1).

The declaration is the ONLY input to opening a port, so the refusals matter more
than the acceptances: a malformed declaration that parses would surface later,
inside a provisioning pass running with elevated rights.
"""

from __future__ import annotations

from pathlib import Path

import pytest

try:
    import yaml
except ImportError:
    pytest.skip("PyYAML not installed", allow_module_level=True)

try:
    import jsonschema
except ImportError:
    jsonschema = None  # type: ignore[assignment]

from otaman_core.test_environment import (
    FIELDS,
    MAX_PORT,
    MIN_PORT,
    PACKAGES_FIELD,
    PORTS_FIELD,
    TEST_ENVIRONMENT_KEY,
    TestEnvironment,
    TestEnvironmentError,
    parse_test_environment,
)

_SCHEMA = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "otaman_core"
    / "schemas"
    / "platform-schema.yaml"
)


def _parse(block: object) -> TestEnvironment:
    return parse_test_environment({TEST_ENVIRONMENT_KEY: block})


class TestAdditiveByConstruction:
    """1.1: a program without the block validates exactly as before."""

    def test_absent_block_declares_nothing(self):
        te = parse_test_environment({"project": "demo"})
        assert te.declares_nothing
        assert te.ports == () and te.packages == ()

    def test_empty_block_declares_nothing(self):
        assert _parse({}).declares_nothing

    def test_absent_fields_declare_nothing(self):
        assert _parse({PORTS_FIELD: [], PACKAGES_FIELD: []}).declares_nothing

    def test_declares_nothing_is_SAYABLE_not_just_empty(self):
        """The pass must say 'declared nothing', not report a successful port step."""
        assert _parse({}).declares_nothing is True
        assert _parse({PORTS_FIELD: [9000]}).declares_nothing is False


class TestPorts:
    def test_a_range_expands_to_concrete_ports(self):
        """The requirement's own scenario declares 8090-8099."""
        te = _parse({PORTS_FIELD: ["8090-8099"]})
        assert te.ports == tuple(range(8090, 8100))
        assert len(te.ports) == 10

    def test_ints_and_ranges_mix_and_sort(self):
        te = _parse({PORTS_FIELD: [9000, "8090-8092", 8080]})
        assert te.ports == (8080, 8090, 8091, 8092, 9000)

    def test_duplicates_collapse(self):
        assert _parse({PORTS_FIELD: ["8090-8092", 8091, 8091]}).ports == (8090, 8091, 8092)

    def test_a_numeric_string_is_accepted(self):
        assert _parse({PORTS_FIELD: ["9000"]}).ports == (9000,)

    def test_declares_port_is_the_only_permission(self):
        te = _parse({PORTS_FIELD: ["8090-8099"]})
        assert te.declares_port(8095)
        assert not te.declares_port(8100), "an undeclared port must never read as declared"

    @pytest.mark.parametrize(
        "bad",
        [0, -1, 65536, 70000, True, None, 9.5, "80x-90", "8090-", "", "   ", [9000]],
        ids=[
            "zero",
            "negative",
            "over-max",
            "way-over",
            "bool",
            "none",
            "float",
            "garbage-range",
            "half-range",
            "empty",
            "blank",
            "nested",
        ],
    )
    def test_a_malformed_port_is_refused(self, bad):
        with pytest.raises(TestEnvironmentError):
            _parse({PORTS_FIELD: [bad]})

    def test_a_backwards_range_is_refused_naming_both_bounds(self):
        with pytest.raises(TestEnvironmentError, match="runs backwards"):
            _parse({PORTS_FIELD: ["9000-8090"]})

    def test_bool_is_not_port_one(self):
        """bool subclasses int; True must not quietly become port 1."""
        with pytest.raises(TestEnvironmentError, match="not a port"):
            _parse({PORTS_FIELD: [True]})

    def test_ports_must_be_a_list(self):
        with pytest.raises(TestEnvironmentError, match="must be a list"):
            _parse({PORTS_FIELD: "8090-8099"})

    def test_the_bounds_are_the_exported_constants(self):
        assert _parse({PORTS_FIELD: [MIN_PORT, MAX_PORT]}).ports == (MIN_PORT, MAX_PORT)


class TestPackages:
    def test_names_are_kept_in_declared_order(self):
        assert _parse({PACKAGES_FIELD: ["podman", "jq"]}).packages == ("podman", "jq")

    def test_duplicates_collapse_preserving_first_position(self):
        assert _parse({PACKAGES_FIELD: ["jq", "podman", "jq"]}).packages == ("jq", "podman")

    def test_whitespace_is_trimmed(self):
        assert _parse({PACKAGES_FIELD: ["  podman  "]}).packages == ("podman",)

    @pytest.mark.parametrize("bad", ["", "   ", None, 3, True, ["jq"]])
    def test_a_non_name_is_refused(self, bad):
        with pytest.raises(TestEnvironmentError, match="not a package name"):
            _parse({PACKAGES_FIELD: [bad]})

    def test_packages_must_be_a_list(self):
        with pytest.raises(TestEnvironmentError, match="must be a list"):
            _parse({PACKAGES_FIELD: "podman"})


class TestMisspellingsAreRefused:
    """A misspelled field silently provisioning nothing is the llm_router class."""

    def test_a_stray_field_is_refused_naming_the_known_ones(self):
        with pytest.raises(TestEnvironmentError, match=r"unknown field\(s\) \['port'\]"):
            _parse({"port": [9000]})

    def test_the_block_must_be_a_mapping(self):
        with pytest.raises(TestEnvironmentError, match="must be a mapping"):
            _parse([9000])


class TestSeamFourOne:
    """Deploy asserts against CORE's definition, never a local copy of the names."""

    def test_the_key_and_field_names_are_exported(self):
        assert TEST_ENVIRONMENT_KEY == "test-environment"
        assert set(FIELDS) == {PORTS_FIELD, PACKAGES_FIELD}

    @pytest.mark.skipif(jsonschema is None, reason="jsonschema not installed")
    def test_the_schema_block_uses_CORES_field_names(self):
        """The drift guard: schema and constants are two copies of one vocabulary."""
        with open(_SCHEMA, encoding="utf-8") as f:
            schema = yaml.safe_load(f)
        block = schema["properties"][TEST_ENVIRONMENT_KEY]
        assert set(block["properties"]) == set(FIELDS), (
            "schema fields drifted from otaman_core.test_environment constants"
        )
        assert block["additionalProperties"] is False

    @pytest.mark.skipif(jsonschema is None, reason="jsonschema not installed")
    def test_the_schema_port_bounds_match_the_constants(self):
        with open(_SCHEMA, encoding="utf-8") as f:
            schema = yaml.safe_load(f)
        integer_branch = [
            b
            for b in schema["properties"][TEST_ENVIRONMENT_KEY]["properties"][PORTS_FIELD]["items"][
                "oneOf"
            ]
            if b.get("type") == "integer"
        ][0]
        assert integer_branch["minimum"] == MIN_PORT
        assert integer_branch["maximum"] == MAX_PORT

    @pytest.mark.skipif(jsonschema is None, reason="jsonschema not installed")
    @pytest.mark.parametrize(
        "block,valid",
        [
            ({PORTS_FIELD: ["8090-8099", 9000], PACKAGES_FIELD: ["podman"]}, True),
            ({}, True),
            ({PORTS_FIELD: [9000]}, True),
            ({"nope": 1}, False),
            ({PORTS_FIELD: [0]}, False),
            ({PORTS_FIELD: [70000]}, False),
            ({PACKAGES_FIELD: [""]}, False),
        ],
        ids=["full", "empty", "ports-only", "stray", "zero", "over-max", "empty-pkg"],
    )
    def test_schema_and_parser_agree_on_each_row(self, block, valid):
        """One table, both validators — each passing its own fixtures is how they drift."""
        with open(_SCHEMA, encoding="utf-8") as f:
            schema = yaml.safe_load(f)
        doc = {
            "project": "demo",
            "version": "1.0",
            "repos": [{"name": "repo-a", "path": "../repo-a", "owner": "agent-a"}],
            TEST_ENVIRONMENT_KEY: block,
        }
        schema_ok = not list(jsonschema.Draft7Validator(schema).iter_errors(doc))
        try:
            parse_test_environment(doc)
            parser_ok = True
        except TestEnvironmentError:
            parser_ok = False
        assert schema_ok == parser_ok == valid, (
            f"{block!r}: schema={schema_ok} parser={parser_ok} expected={valid}"
        )
