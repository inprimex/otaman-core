"""CLAUDE.md must not contradict the build it describes.

Adapted from otaman-cli's guard (cli #356), written after a citation of cli's
``pyproject.toml`` exposed that cli's own CLAUDE.md said "Python 3.10+" while the
build had declared ``>=3.11`` — the contributor doc recommending the exact
interpreter the build was fixed to reject.

Core did not have that defect when checked on 2026-12-25; these assertions exist
so it cannot acquire it. What recurs is a VERSION NUMBER drifting out of a
sentence, so the assertions are cheap and textual on purpose — the expensive
version would parse prose.

**Deliberately NOT copied from cli's version**: its test forbidding ``uv run`` as
the documented test command. That is correct for cli, whose declared
``otaman-core``/``otaman-adapters`` dependencies are published to no index with no
``[tool.uv.sources]``, making ``uv run`` unsatisfiable there. Core's dependencies
are all on PyPI and ``uv run`` genuinely works here, so importing that assertion
would forbid a path that is this repo's documented and working one.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
CLAUDE_MD = REPO / "CLAUDE.md"
PYPROJECT = REPO / "pyproject.toml"
WORKFLOW = REPO / ".github" / "workflows" / "test.yml"

OS_PROSE = {"ubuntu": "Linux", "macos": "macOS", "windows": "Windows"}


@pytest.fixture(scope="module")
def declared_floor() -> str:
    m = re.search(r'^requires-python\s*=\s*"([^"]+)"', PYPROJECT.read_text(encoding="utf-8"), re.M)
    assert m, "pyproject has no requires-python"
    return m.group(1)


@pytest.fixture(scope="module")
def matrix() -> tuple[list[str], list[str]]:
    """The OS and Python lists the CI matrix actually runs."""
    text = WORKFLOW.read_text(encoding="utf-8")
    os_m = re.search(r"^\s*os:\s*\[([^\]]+)\]", text, re.M)
    py_m = re.search(r"^\s*python-version:\s*\[([^\]]+)\]", text, re.M)
    assert os_m and py_m, "could not find the CI matrix in test.yml"
    oses = [v.strip().strip("'\"") for v in os_m.group(1).split(",")]
    pys = [v.strip().strip("'\"") for v in py_m.group(1).split(",")]
    return oses, pys


def test_the_declared_floor_is_3_11_or_higher(declared_floor: str) -> None:
    """Guard the premise: if the floor moves, re-read the assertions below rather
    than quietly comparing against a number nobody checked."""
    m = re.match(r">=(\d+)\.(\d+)", declared_floor)
    assert m, f"unexpected requires-python form: {declared_floor}"
    assert (int(m.group(1)), int(m.group(2))) >= (3, 11), declared_floor


def test_claude_md_states_the_declared_python_floor(declared_floor: str) -> None:
    floor = declared_floor.lstrip(">=")
    assert f"Python {floor}+" in CLAUDE_MD.read_text(encoding="utf-8"), (
        f"CLAUDE.md does not state the declared floor (`{declared_floor}`)"
    )


def test_claude_md_states_no_lower_floor(declared_floor: str) -> None:
    """A stale lower floor surviving beside a corrected one.

    The forbidden set is DERIVED from ``requires-python``, not enumerated. An
    enumerated list passes its own admission check and then quietly stops covering
    its target: a hardcoded ``["3.8+", "3.9+", "3.10+"]`` goes vacuous the moment
    the floor moves to 3.12, because "Python 3.11+" is not in it. That is
    cli-agent's ``blind-check-decay`` (SCR 2026-12-10, approved 12-23), and this
    test shipped with an instance of it in core #155 — fixed here, after
    cli #359 fixed the same thing in the test core #155 was adapted from.

    A list goes stale silently; a derivation cannot.
    """
    major, minor = (int(p) for p in declared_floor.lstrip(">=").split("."))
    text = CLAUDE_MD.read_text(encoding="utf-8")
    forbidden = [f"Python {major}.{n}+" for n in range(minor)]
    assert forbidden, f"derivation produced nothing for floor {declared_floor!r}"
    found = [stale for stale in forbidden if stale in text]
    assert found == [], f"CLAUDE.md claims {found} while `requires-python = {declared_floor}`"


def test_claude_md_names_every_os_the_matrix_runs(matrix: tuple[list[str], list[str]]) -> None:
    """Core's macOS legs BLOCK merges (no continue-on-error; ci-ok needs every leg).

    If anyone makes a leg advisory or drops it — a live question as of 2026-12-25,
    since the platform holds macOS support while core still gates on it — this
    forces the prose to be rewritten instead of silently over-promising.
    """
    oses, _ = matrix
    text = CLAUDE_MD.read_text(encoding="utf-8")
    families = {raw.split("-")[0] for raw in oses}
    for family in families:
        assert family in OS_PROSE, f"unmapped CI os family {family!r}; teach this test its name"

    # Both directions. Matrix-not-in-prose is under-promising; prose-not-in-matrix
    # is the over-promise, and only the second is caught by naming an OS the CI
    # no longer runs. The first version of this test checked one direction while
    # its docstring claimed the other.
    run = {OS_PROSE[f] for f in families}
    claimed = {prose for prose in OS_PROSE.values() if prose in text}
    assert run - claimed == set(), f"CI runs {sorted(run - claimed)} but CLAUDE.md omits them"
    assert claimed - run == set(), (
        f"CLAUDE.md claims {sorted(claimed - run)} but the CI matrix no longer runs them"
    )


def test_claude_md_states_the_python_range_the_matrix_runs(
    matrix: tuple[list[str], list[str]],
) -> None:
    _, pys = matrix
    text = CLAUDE_MD.read_text(encoding="utf-8")
    assert f"Python {pys[0]}–{pys[-1]}" in text, (
        f"CI runs Python {pys}; CLAUDE.md does not state that range "
        f"(expected 'Python {pys[0]}–{pys[-1]}', with an en dash)"
    )


def test_every_documented_uv_command_names_a_real_target() -> None:
    """A documented command naming a path that does not exist is the same defect
    class as a stale version — prose describing a build that moved."""
    text = CLAUDE_MD.read_text(encoding="utf-8")
    for path in re.findall(r"uv run (?:mypy|pytest) (\S+)", text):
        assert (REPO / path).exists(), f"CLAUDE.md documents a command targeting missing {path!r}"
