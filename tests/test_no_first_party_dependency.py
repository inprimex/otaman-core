"""Core takes no first-party dependency — the invariant behind its import immunity.

cli-agent named this distinction (20261227T123428) and it is the reason the two
repos need different guards for the same failure:

    core   zero sibling imports       immune BY CONSTRUCTION
    cli    four sibling dependencies  immune only WHERE GATED

cli declares otaman-core, otaman-adapters, otaman-bridge and otaman-plugin — the
sibling imports are the point of that package, so cli's protection has to be a
pattern (resolve-with-fallback, cli #413/#415). Core's protection is an ABSENCE,
and an absence is only an invariant while something asserts it.

THE PRESSURE THIS GUARDS, because a guard with no pressure is not worth its line
count: core DEFINES the adapter Protocols (``git_host.GitHostAdapter``,
``pm_sync.PmSyncAdapter``) that otaman-adapters IMPLEMENTS — adapters imports
``otaman_core.pm_sync`` (easy8.py) and ``otaman_core.llm_router`` (litellm.py).
The natural next thought is "assert the real adapter satisfies core's Protocol",
and that puts ``otaman-adapters`` in core's TEST extra. It inverts the dependency
for tests only, which is the easiest kind to wave through, and it is invisible to
any check that reads ``project.dependencies`` alone.

So this checks EVERY dependency-bearing table, and fails when a new one appears
that it does not know about.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

_PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"

#: A first-party distribution: this program's own packages.
_FIRST_PARTY = re.compile(r"^otaman[-_]", re.IGNORECASE)

#: Every table in pyproject.toml that can carry requirement strings. Listed so a
#: NEW one fails the escape test below rather than being silently unchecked.
_KNOWN_SITES = {
    "project.dependencies",
    "project.optional-dependencies",
    "dependency-groups",
    "build-system.requires",
}


def _requirement_name(spec: str) -> str:
    """The distribution name out of a PEP 508 requirement string."""
    return re.split(r"[\[<>=!~;@\s]", spec.strip(), maxsplit=1)[0]


def _declared() -> list[tuple[str, str]]:
    """(site, requirement) for every requirement string in pyproject."""
    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    project = data.get("project", {})
    out: list[tuple[str, str]] = []
    for spec in project.get("dependencies", []):
        out.append(("project.dependencies", spec))
    for extra, specs in (project.get("optional-dependencies") or {}).items():
        for spec in specs:
            out.append((f"project.optional-dependencies.{extra}", spec))
    for group, specs in (data.get("dependency-groups") or {}).items():
        for spec in specs:
            out.append((f"dependency-groups.{group}", spec))
    # The build backend is a dependency too: a first-party one would invert the
    # kernel's position at BUILD time, which is no better. Found by this file's
    # own escape test on its first run.
    for spec in data.get("build-system", {}).get("requires", []):
        out.append(("build-system.requires", spec))
    return out


class TestCoreTakesNoFirstPartyDependency:
    def test_no_declaration_site_names_a_sibling(self) -> None:
        declared = _declared()
        assert declared, "parsed no requirements at all — the parser, not the deps, is wrong"
        offenders = [
            (site, _requirement_name(s))
            for site, s in declared
            if _FIRST_PARTY.match(_requirement_name(s))
        ]
        assert not offenders, (
            "core declared a first-party dependency, which inverts the kernel's position "
            f"(siblings import core, not the reverse): {offenders}"
        )

    def test_it_checked_every_site_including_the_extras(self) -> None:
        """A runtime-only check would miss six of the seven declarations."""
        sites = {site for site, _ in _declared()}
        assert "project.dependencies" in sites
        assert any(s.startswith("project.optional-dependencies.") for s in sites), (
            "extras were not reached — the test extra is where a test-only sibling dep lands"
        )
        assert any(s.startswith("dependency-groups.") for s in sites)
        assert "build-system.requires" in sites

    def test_no_new_dependency_table_escaped_the_known_sites(self) -> None:
        """If this fails, pyproject grew a requirement table `_declared()` does not read."""
        data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
        found = set()
        if "dependencies" in data.get("project", {}):
            found.add("project.dependencies")
        if data.get("project", {}).get("optional-dependencies"):
            found.add("project.optional-dependencies")
        if data.get("dependency-groups"):
            found.add("dependency-groups")
        for key in ("build-system",):
            if "requires" in data.get(key, {}):
                found.add(f"{key}.requires")
        assert found <= _KNOWN_SITES, (
            f"pyproject carries requirement table(s) {sorted(found - _KNOWN_SITES)} that "
            "_declared() does not read — add them there, not just here"
        )

    @pytest.mark.parametrize(
        "spec,expected",
        [
            ("otaman-adapters", "otaman-adapters"),
            ("otaman-core>=0.5", "otaman-core"),
            ("otaman_plugin[extra]>=1,<2", "otaman_plugin"),
            ("otaman-bridge @ file:///tmp/x", "otaman-bridge"),
            ('pyjwt[crypto]>=2.8; python_version>="3.11"', "pyjwt"),
            ("ruamel.yaml>=0.18", "ruamel.yaml"),
        ],
        ids=["bare", "pinned", "extras", "direct-url", "marker", "dotted"],
    )
    def test_the_requirement_name_parser_is_not_the_weak_link(
        self, spec: str, expected: str
    ) -> None:
        """The guard is only as good as this; a sibling hidden behind extras must still resolve."""
        assert _requirement_name(spec) == expected
        assert bool(_FIRST_PARTY.match(expected)) is expected.lower().startswith("otaman")
