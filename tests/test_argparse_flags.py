"""Tests for the argparse unknown-flag helper (hosted for cli + bridge)."""

from __future__ import annotations

import argparse

from otaman_core.argparse_flags import known_options, unknown_argparse_flags


def _parser_with_subcommands() -> argparse.ArgumentParser:
    """Mirrors the shape that defeats argparse's own reporting: a REQUIRED subparser."""
    p = argparse.ArgumentParser(prog="accounts")
    p.add_argument("--verbose", action="store_true")
    subs = p.add_subparsers(dest="subcommand", required=True)
    add = subs.add_parser("add")
    add.add_argument("--config-dir")
    subs.add_parser("list")
    return p


class TestKnownOptions:
    def test_it_reaches_SUBPARSER_options(self) -> None:
        """The whole point: `accounts add --config-dir` must stay legal.

        A parser-level-only walk returns {--verbose, -h, --help} and would refuse
        a flag the command actually accepts.
        """
        known = known_options(_parser_with_subcommands())
        assert "--config-dir" in known, "subparser options were not reached"
        assert {"--verbose", "-h", "--help"} <= known

    def test_a_flat_parser_still_works(self) -> None:
        p = argparse.ArgumentParser()
        p.add_argument("--only")
        assert "--only" in known_options(p)

    def test_the_walk_carries_cycle_protection_in_SOURCE(self) -> None:
        """Read the source, because the behavioural test below HANGS without it.

        Removing the `seen` check does not make `test_it_terminates_...` fail —
        it makes it run forever, so CI reports a job timeout on nine matrix legs
        rather than naming the cause. Measured by sabotage: that run had to be
        killed at 120s. This assertion turns the same defect into an immediate,
        named failure, the same reason #162 gave its subprocess probes
        stdin=DEVNULL.
        """
        import ast
        from pathlib import Path

        from otaman_core import argparse_flags

        src = Path(argparse_flags.__file__).read_text(encoding="utf-8")
        fn = next(
            n
            for n in ast.walk(ast.parse(src))
            if isinstance(n, ast.FunctionDef) and n.name == "known_options"
        )
        guards = [
            n
            for n in ast.walk(fn)
            if isinstance(n, ast.Compare)
            and any(isinstance(op, ast.In) for op in n.ops)
            and any(isinstance(c, ast.Name) and c.id == "seen" for c in n.comparators)
        ]
        assert guards, (
            "known_options no longer tests membership in `seen`. A parser graph with "
            "a cycle will walk forever and the behavioural test will HANG rather "
            "than fail."
        )

    def test_it_terminates_on_a_self_referential_parser(self) -> None:
        """Behavioural companion to the source check above. HANGS if the guard goes."""
        p = argparse.ArgumentParser()
        subs = p.add_subparsers()
        child = subs.add_parser("child")
        child_subs = child.add_subparsers()
        child_subs._name_parser_map["loop"] = p  # type: ignore[attr-defined]
        assert "-h" in known_options(p)


class TestUnknownArgparseFlags:
    def test_it_names_an_unknown_flag(self) -> None:
        p = _parser_with_subcommands()
        assert unknown_argparse_flags(p, ["--zzz-not-a-flag"]) == ["--zzz-not-a-flag"]

    def test_a_known_subparser_flag_is_not_reported(self) -> None:
        p = _parser_with_subcommands()
        assert unknown_argparse_flags(p, ["add", "--config-dir", "/tmp"]) == []

    def test_positionals_and_values_are_ignored(self) -> None:
        p = _parser_with_subcommands()
        assert unknown_argparse_flags(p, ["add", "somevalue"]) == []

    def test_a_negative_number_is_not_a_mistyped_flag(self) -> None:
        p = _parser_with_subcommands()
        assert unknown_argparse_flags(p, ["-5", "-3.25"]) == []

    def test_a_bare_hyphen_is_stdin_not_a_flag(self) -> None:
        p = _parser_with_subcommands()
        assert unknown_argparse_flags(p, ["-"]) == []

    def test_order_is_preserved_and_duplicates_collapse(self) -> None:
        p = _parser_with_subcommands()
        assert unknown_argparse_flags(p, ["--bbb", "--aaa", "--bbb"]) == ["--bbb", "--aaa"]

    def test_it_returns_rather_than_prints(self) -> None:
        """The caller names its own verb; this must not own the message."""
        p = _parser_with_subcommands()
        result = unknown_argparse_flags(p, ["--nope"])
        assert isinstance(result, list) and result == ["--nope"]


class TestItStaysALeaf:
    """It must import nothing from this package, so any script can use it."""

    def test_no_first_party_imports(self) -> None:
        from pathlib import Path

        from otaman_core import argparse_flags

        source = Path(argparse_flags.__file__).read_text(encoding="utf-8")
        offenders = [
            line
            for line in source.splitlines()
            if line.startswith(("import ", "from "))
            and ("otaman_core" in line or "otaman_cli" in line)
        ]
        assert offenders == [], f"the leaf gained a first-party import: {offenders}"
