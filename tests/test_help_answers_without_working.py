"""Every `python -m otaman_core.<mod>` entry point answers --help without doing work.

The cautious keystroke — asking a command what its options are — must not be the
one that acts. Measured in core on 2026-12-25, before this test existed:

    observers           exit 2   usage on STDERR (rejected --help, did not answer it)
    validate_message    exit 2   "ERROR: Not found: <cwd>/--help"      <- read as a PATH
    validate_platform   exit 2   "ERROR: Config file not found: --help" <- read as a PATH
    changelog_fragment  exit 0   usage (argparse handles it)

Neither of the two path cases writes anything, so core's instance was confusing
rather than dangerous. The fleet's is not: cli measured --help *executing the
command* in 7 of 72 verbs (cli #357/#358), and on installed v0.5.24
`otaman human remove --help` reaches the sudo mechanism and reports
"[+] removed --help" with exit 0 (cli broadcast 20261225T180802, fixed cli #360).
cli's own knowledge entry names the fix shape: "Put the predicate in ONE place …
a shared wants_help(args) plus a ratchet over the stragglers." This is core's
ratchet.

Entry points are DISCOVERED, not listed, so a new module is covered the day it
lands rather than the day someone remembers to add it here.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "src"
PKG = SRC / "otaman_core"

#: A module is a CLI entry point if it defines main()/_main() -- including the
#: async form -- or carries a __main__ guard.
#:
#: The `async def` and `__main__.py` arms were added after cli-agent pointed out
#: (20261225T184052) that their own derivation "enumerated ast.Constant only and
#: silently dropped a starred name ... a derivation that skips an element is just
#: a shorter hand-written list". Audited core when they said so: neither form
#: exists here today, so this closes a LATENT gap rather than a live one -- which
#: is the point, since the gap would open on the day someone adds the form and
#: the suite would stay green.
_ENTRY = re.compile(r"^(?:async\s+)?def _?main\(|^if __name__ == [\"']__main__[\"']", re.M)


def _entry_point_modules() -> list[str]:
    """Every module in the package exposing a CLI entry point.

    Underscore-prefixed modules are skipped as private; a test asserts none of
    them carries an entry point, so the skip cannot hide one.
    """
    found = []
    for path in sorted(PKG.glob("*.py")):
        if path.name.startswith("_") and path.name != "__main__.py":
            continue
        if _ENTRY.search(path.read_text(encoding="utf-8")):
            found.append(path.stem)
    return found


def test_discovery_finds_the_known_entry_points() -> None:
    """Guard the guard: a discovery that finds nothing passes vacuously."""
    mods = _entry_point_modules()
    assert mods, "no CLI entry points discovered — the pattern stopped matching"
    for expected in ("observers", "validate_message", "validate_platform", "changelog_fragment"):
        assert expected in mods, f"{expected} has a main() but was not discovered: {mods}"


#: argv ORDERS to probe, not just the two-token shape anyone would type first.
#:
#: cli-agent's #363 (20261225T191946): their guard asserted nothing is written
#: during `<action> --help`, they restored the real defect, and it STAYED GREEN —
#: because the incident form was `knowledge sweep --apply --help`, with the
#: destructive flag BETWEEN the action and the help. "If you are writing a guard
#: for an argument-order defect, enumerate the ORDERS. Mine tested the shape I
#: happened to type."
#:
#: Core has no destructive verb, so the stake here is lower: the failure mode is
#: a confusing error instead of a mutation. The ORDER blind spot is identical
#: though — `any(a in ("-h","--help") ...)` and `sys.argv[1] == "--help"` are
#: indistinguishable to a single-shape probe, and only the first is correct.
HELP_ARGV_ORDERS: tuple[tuple[str, ...], ...] = (
    ("--help",),
    ("-h",),
    ("some-positional", "--help"),  # help AFTER a positional
    ("--all", "--help"),  # help AFTER a flag
    ("--help", "some-positional"),  # help BEFORE a positional
)


def _run_help(module: str, argv: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    return subprocess.run(
        [sys.executable, "-m", f"otaman_core.{module}", *argv],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        cwd=SRC,
        # Closed stdin on purpose: if a --help short-circuit regressed in a module
        # that reads stdin (validate_message --stdin), an inherited stdin would
        # make this HANG rather than fail, and a hanging test gets a longer
        # timeout rather than a fix.
        stdin=subprocess.DEVNULL,
    )


@pytest.mark.parametrize("argv", HELP_ARGV_ORDERS, ids=lambda a: " ".join(a))
@pytest.mark.parametrize("module", _entry_point_modules())
def test_help_answers_with_usage_and_exit_zero(module: str, argv: tuple[str, ...]) -> None:
    proc = _run_help(module, argv)
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 0, (
        f"`python -m otaman_core.{module} {' '.join(argv)}` exited {proc.returncode}, "
        f"not 0. An explicit --help is a SUCCESSFUL request in EVERY argv position; "
        f"a non-zero exit means it was rejected or fell through to the work. "
        f"Output: {combined[:200]!r}"
    )
    assert "usage:" in proc.stdout.lower(), (
        f"`{' '.join(argv)}` printed no usage on stdout. Output: {combined[:200]!r}"
    )


@pytest.mark.parametrize("argv", HELP_ARGV_ORDERS, ids=lambda a: " ".join(a))
@pytest.mark.parametrize("module", _entry_point_modules())
def test_help_does_not_fall_through_to_the_work(module: str, argv: tuple[str, ...]) -> None:
    """The fall-through symptom: a token read as a positional and acted on."""
    proc = _run_help(module, argv)
    combined = proc.stdout + proc.stderr
    offenders = [
        line
        for line in combined.splitlines()
        if ("--help" in line or "some-positional" in line)
        and re.search(r"error|not found|no such file|cannot|invalid", line, re.I)
    ]
    assert offenders == [], (
        f"{module} reported a failure naming a token from `{' '.join(argv)}`, so it "
        f"was consumed as a VALUE rather than answered: {offenders}"
    )


class TestDiscoveryHasNoBlindSpot:
    """A derivation that skips an element is just a shorter hand-written list.

    cli-agent's warning, from their own #360 where an ast.Constant-only walk
    dropped a starred name and produced 5 pairs where 10 were owed. These assert
    the forms this discovery would NOT recognise are absent, so the suite fails
    the day one appears instead of silently under-covering.
    """

    def test_no_private_module_hides_an_entry_point(self) -> None:
        offenders = [
            p.name
            for p in PKG.glob("_*.py")
            if p.name != "__main__.py" and _ENTRY.search(p.read_text(encoding="utf-8"))
        ]
        assert offenders == [], (
            f"a private module exposes a CLI entry point the discovery skips: {offenders}"
        )

    def test_every_declared_console_script_is_covered(self) -> None:
        """`[project.scripts]` installs entry points this file never globs for.

        None are declared today. If one is added, it must resolve to a module the
        discovery already covers, or this fails and the recognizer has to learn it.
        """
        pyproject = (PKG.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
        block = re.search(r"^\[project\.scripts\](.*?)(?=^\[|\Z)", pyproject, re.M | re.S)
        if block is None:
            return  # nothing declared; nothing to cover
        targets = re.findall(r"=\s*\"([A-Za-z0-9_.]+)", block.group(1))
        discovered = set(_entry_point_modules())
        uncovered = [t for t in targets if t.split(":")[0].rsplit(".", 1)[-1] not in discovered]
        assert uncovered == [], (
            f"console scripts point at modules the --help ratchet does not cover: {uncovered}"
        )
