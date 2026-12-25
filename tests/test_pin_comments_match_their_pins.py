"""A comment citing a version must cite the version actually pinned.

Dependabot edits the version STRING and leaves the prose beside it untouched. On
2026-12-25, core #148 proposed:

    - "ruff==0.16.9",  # pin exact (F182 — no CI tooling drift); 0.16.9 lockstep
                         per spec-agent 20261006T190653
    + "ruff==0.17.7",  # pin exact (F182 — no CI tooling drift); 0.16.9 lockstep
                         per spec-agent 20261006T190653

— a comment naming 0.16.9, citing spec-agent's lockstep ruling as the reason,
sitting beside a 0.17.7 pin. The citation becomes evidence for a number that is
no longer there, which is worse than no comment: the next agent reads it as the
ruled version.

Same drift class as cli's CLAUDE.md claiming "Python 3.10+" beside a `>=3.11`
pin (cli #356), which `test_claude_md_matches_the_build.py` now guards — but that
test reads CLAUDE.md and would never look here.

The forbidden state is DERIVED, not enumerated: both sides are read out of the
file and compared, so this cannot go stale when the pin legitimately moves. A
hardcoded "0.16.9" would be the blind-check-decay this repo already shipped once
(#155, fixed in #156).
"""

from __future__ import annotations

import re
from pathlib import Path

PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"

#: A pinned requirement with a trailing comment: `"pkg==1.2.3",  # prose`
_PINNED_WITH_COMMENT = re.compile(
    r'"(?P<pkg>[A-Za-z0-9_.\-]+)\s*==\s*(?P<version>\d+(?:\.\d+)+)"[^#\n]*#(?P<comment>.*)$'
)

#: A dotted version inside prose. `F182` and the bus stem `20261006T190653` carry
#: digits but no dot, so neither is mistaken for a version.
_VERSION_IN_PROSE = re.compile(r"\b\d+(?:\.\d+)+\b")


def _pins_with_comments() -> list[tuple[int, str, str, str]]:
    found = []
    for lineno, line in enumerate(PYPROJECT.read_text(encoding="utf-8").splitlines(), 1):
        if m := _PINNED_WITH_COMMENT.search(line):
            found.append((lineno, m["pkg"], m["version"], m["comment"]))
    return found


def test_the_scan_finds_the_pins_it_is_meant_to_guard() -> None:
    """Guard the guard: a regex that matches nothing passes vacuously.

    Core pins ruff exactly per ce-lint-standard, so there is at least one.
    """
    pins = _pins_with_comments()
    assert pins, (
        "no pinned requirement with a trailing comment was found in pyproject.toml — "
        "either the pins moved or this pattern stopped matching; both need a human"
    )
    assert any(pkg == "ruff" for _, pkg, _, _ in pins), (
        f"ruff's exact pin is the one this exists for; found {[p[1] for p in pins]}"
    )


def test_a_comment_citing_a_version_cites_the_pinned_one() -> None:
    mismatches = []
    for lineno, pkg, version, comment in _pins_with_comments():
        cited = _VERSION_IN_PROSE.findall(comment)
        wrong = [c for c in cited if c != version]
        if wrong:
            mismatches.append(
                f"pyproject.toml:{lineno} pins {pkg}=={version} but its comment cites {wrong}"
            )
    assert mismatches == [], (
        "a comment names a version the pin no longer carries:\n  " + "\n  ".join(mismatches)
    )
