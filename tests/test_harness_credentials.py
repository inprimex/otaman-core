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

from otaman_core import harness_credentials as hc
from otaman_core.harness_credentials import (
    HarnessCredentials,
    HarnessCredentialsError,
    parse_harness_credentials,
)
from otaman_core.spawn import OTAMAN_HARNESS_CREDENTIALS_KEY

K = OTAMAN_HARNESS_CREDENTIALS_KEY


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
