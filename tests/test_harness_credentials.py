"""`harness-credential-cascade` 2.1/2.2 — the declaration's shape and its reader.

2.2's constraint is structural, not behavioural: the declaration is read through
the existing program-context accessors, never by re-parsing `platform.yaml`. A
behavioural test cannot see that — a module that opened the file itself would
return the same values. So the last test reads the AST.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml

try:
    import jsonschema
except ImportError:  # pragma: no cover - mirrors tests/test_test_environment.py
    jsonschema = None

from otaman_core import harness_credentials as hc
from otaman_core.harness_credentials import (
    HarnessCredentials,
    HarnessCredentialsError,
    parse_harness_credentials,
)
from otaman_core.spawn import OTAMAN_HARNESS_CREDENTIALS_KEY

K = OTAMAN_HARNESS_CREDENTIALS_KEY

_SCHEMA = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "otaman_core"
    / "schemas"
    / "platform-schema.yaml"
)


def _schema() -> dict:
    with open(_SCHEMA, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _doc(block: object) -> dict:
    return {
        "project": "demo",
        "version": "1.0",
        "repos": [{"name": "repo-a", "path": "../repo-a", "owner": "agent-a"}],
        K: block,
    }


class TestDeclaresNothingIsLegal:
    """A program without the block behaves exactly as before (the additive rule)."""

    def test_absent_block(self) -> None:
        assert parse_harness_credentials({}).declares_nothing

    def test_explicit_empty_list(self) -> None:
        assert parse_harness_credentials({K: []}).declares_nothing

    def test_absent_is_not_an_error(self) -> None:
        assert parse_harness_credentials({"project": "x"}) == HarnessCredentials()


class TestMalformedIsRefusedLoudly:
    """The failure these would otherwise produce arrives inside a launcher mid-spawn."""

    def test_a_bare_string_is_not_a_list(self) -> None:
        """The likely typo: `harness_credentials: ANTHROPIC_API_KEY` with no dash."""
        with pytest.raises(HarnessCredentialsError, match="must be a list"):
            parse_harness_credentials({K: "ANTHROPIC_API_KEY"})

    def test_a_non_string_entry(self) -> None:
        with pytest.raises(HarnessCredentialsError, match="must be strings"):
            parse_harness_credentials({K: [1]})

    def test_a_name_the_launcher_could_not_export(self) -> None:
        with pytest.raises(HarnessCredentialsError, match="not a valid environment"):
            parse_harness_credentials({K: ["not-a-var"]})

    def test_the_refusal_names_the_offending_entry(self) -> None:
        with pytest.raises(HarnessCredentialsError, match="not-a-var"):
            parse_harness_credentials({K: ["ANTHROPIC_API_KEY", "not-a-var"]})


class TestTheDeclaration:
    def test_names_are_order_stable_and_deduped(self) -> None:
        got = parse_harness_credentials({K: ["B", "A", "B"]}).names
        assert got == ("B", "A")

    def test_it_keys_off_cores_published_constant_not_a_literal(self) -> None:
        """Seam 5.1: no side may spell the key locally — including this one."""
        assert parse_harness_credentials({"harness_credentials": ["A"]}).names == ("A",)
        assert K == "harness_credentials"


class TestItDoesNotReparsePlatformYaml:
    """2.2, asserted structurally — behaviour cannot distinguish this."""

    def test_the_module_never_opens_a_file_or_loads_yaml(self) -> None:
        src = Path(hc.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        banned = {"open", "read_text", "safe_load", "load"}
        calls: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")
                if name in banned:
                    calls.append(f"{name} at line {node.lineno}")
        assert calls == [], (
            f"2.2 forbids this module reading platform.yaml itself; found {calls}. "
            "Callers pass an already-parsed mapping from the existing accessor."
        )

    def test_it_imports_no_yaml_parser(self) -> None:
        src = Path(hc.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        mods: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods += [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods.append(node.module)
        assert not any("yaml" in m for m in mods), f"imports a yaml parser: {mods}"


class TestTheSchemaAcceptsWhatTheParserReads:
    """The gap this class was added for, and the guard against its recurrence.

    2.1 shipped the constant, the parser and the published shape in v0.5.28 while
    `platform-schema.yaml` still had no such property and `additionalProperties:
    false` at its root — so a declaration was READABLE by the code that consumes
    it and ILLEGAL to the schema that guards it, and `otaman init` refused any
    program that declared one (spec-agent, measured on tenant e2e01,
    20261227T112200).

    Nothing in this file could have caught that, because it mirrored
    `test_environment`'s PARSER and not its drift guard. These are that guard.
    """

    @pytest.mark.skipif(jsonschema is None, reason="jsonschema not installed")
    def test_the_key_is_a_declared_root_property(self) -> None:
        assert K in _schema()["properties"], (
            f"{K!r} is importable and parsed but not declared in platform-schema.yaml, "
            "whose root sets additionalProperties: false — so declaring it fails init"
        )

    @pytest.mark.skipif(jsonschema is None, reason="jsonschema not installed")
    @pytest.mark.parametrize(
        "block,valid",
        [
            (["ANTHROPIC_API_KEY"], True),
            ([], True),
            (["ANTHROPIC_API_KEY", "GH_TOKEN"], True),
            (["_LEADING_UNDERSCORE"], True),
            (["  PADDED  "], True),
            (["ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"], True),
            ("ANTHROPIC_API_KEY", False),
            ([{"name": "ANTHROPIC_API_KEY"}], False),
            (["9LEADING_DIGIT"], False),
            (["HAS-HYPHEN"], False),
            (["HAS SPACE"], False),
            ([""], False),
            ({"names": ["ANTHROPIC_API_KEY"]}, False),
        ],
        ids=[
            "one",
            "empty",
            "two",
            "underscore-first",
            "padded",
            "duplicate",
            "bare-string",
            "mapping-entry",
            "leading-digit",
            "hyphen",
            "inner-space",
            "empty-name",
            "mapping-block",
        ],
    )
    def test_schema_and_parser_agree_on_each_row(self, block: object, valid: bool) -> None:
        """One table, both validators — each passing its own fixtures is how they drift."""
        doc = _doc(block)
        schema_ok = not list(jsonschema.Draft7Validator(_schema()).iter_errors(doc))
        try:
            parse_harness_credentials(doc)
            parser_ok = True
        except HarnessCredentialsError:
            parser_ok = False
        assert schema_ok == parser_ok == valid, (
            f"{block!r}: schema={schema_ok} parser={parser_ok} expected={valid}"
        )

    @pytest.mark.skipif(jsonschema is None, reason="jsonschema not installed")
    def test_a_program_without_the_block_still_validates(self) -> None:
        doc = _doc([])
        del doc[K]
        assert not list(jsonschema.Draft7Validator(_schema()).iter_errors(doc))
        assert parse_harness_credentials(doc).declares_nothing


class TestEveryBlockKeyConstantIsADeclaredRootProperty:
    """The class-level guard: this gap was found by hand, on a tenant, after shipping.

    The instance above is one block. Core publishes a constant per top-level
    `platform.yaml` block it owns, and EVERY one of them is a declaration the
    root's `additionalProperties: false` will refuse unless the schema names it.
    So assert the population, not the instance — a block added with a constant and
    no schema property fails here instead of in someone's `otaman init`.

    Constants keying a DIFFERENT document are deliberately excluded by name rather
    than by pattern: `registry_access.DEFAULT_RECORDS_KEY` ("outcomes") keys the
    outcomes register file, whose own schema declares it.
    """

    def test_the_known_block_keys_are_all_declared(self) -> None:
        from otaman_core.test_environment import TEST_ENVIRONMENT_KEY

        root = _schema()["properties"]
        missing = [k for k in (TEST_ENVIRONMENT_KEY, K) if k not in root]
        assert not missing, f"block-key constants absent from platform-schema.yaml: {missing}"

    def test_no_new_block_key_constant_escaped_this_list(self) -> None:
        """If this fails, a constant was added — add it above, with a schema property."""
        import re

        pat = re.compile(r'^([A-Z][A-Z0-9_]*KEY)\s*(?::\s*str)?\s*=\s*"([^"]+)"', re.M)
        src = Path(__file__).resolve().parent.parent / "src" / "otaman_core"
        found = {
            m.group(1)
            for path in src.rglob("*.py")
            for m in pat.finditer(path.read_text(encoding="utf-8"))
        }
        known = {"TEST_ENVIRONMENT_KEY", "OTAMAN_HARNESS_CREDENTIALS_KEY", "DEFAULT_RECORDS_KEY"}
        assert found <= known, (
            f"new *_KEY constant(s) {sorted(found - known)}: if it names a platform.yaml "
            "top-level block, declare it in platform-schema.yaml and list it above"
        )
