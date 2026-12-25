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

#: A module is a CLI entry point if it defines main()/_main() or has a __main__ guard.
_ENTRY = re.compile(r"^def _?main\(|^if __name__ == [\"']__main__[\"']", re.M)


def _entry_point_modules() -> list[str]:
    found = []
    for path in sorted(PKG.glob("*.py")):
        if path.name.startswith("_"):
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


@pytest.mark.parametrize("module", _entry_point_modules())
def test_help_answers_with_usage_and_exit_zero(module: str) -> None:
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    proc = subprocess.run(
        [sys.executable, "-m", f"otaman_core.{module}", "--help"],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        cwd=SRC,
    )
    combined = proc.stdout + proc.stderr
    assert proc.returncode == 0, (
        f"`python -m otaman_core.{module} --help` exited {proc.returncode}, not 0. "
        f"An explicit --help is a SUCCESSFUL request; a non-zero exit means it was "
        f"rejected or fell through to the work. Output: {combined[:200]!r}"
    )
    assert "usage:" in proc.stdout.lower(), (
        f"`--help` printed no usage on stdout. Output: {combined[:200]!r}"
    )


@pytest.mark.parametrize("module", _entry_point_modules())
def test_help_does_not_fall_through_to_the_work(module: str) -> None:
    """The fall-through symptom: --help read as a positional argument.

    `ERROR: Not found: <cwd>/--help` is the shape this caught in validate_message
    and validate_platform — the flag taken as a path and the work attempted.
    """
    env = {**os.environ, "PYTHONPATH": str(SRC)}
    proc = subprocess.run(
        [sys.executable, "-m", f"otaman_core.{module}", "--help"],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        cwd=SRC,
    )
    combined = proc.stdout + proc.stderr
    # Usage text legitimately documents the flag (argparse prints "-h, --help"),
    # so the presence of the string proves nothing. The SYMPTOM is --help named
    # inside a failure about a missing path, which is the flag consumed as a value.
    offenders = [
        line
        for line in combined.splitlines()
        if "--help" in line
        and re.search(r"error|not found|no such file|cannot|invalid", line, re.I)
    ]
    assert offenders == [], (
        f"{module} reported a failure naming --help, so the flag was consumed as a "
        f"VALUE rather than answered: {offenders}"
    )
