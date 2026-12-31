"""Zone check — a pull request from an agent stays inside its zones.

``path-ownership-enforcement`` D4. The write guard sees shell writes only on a
best-effort basis; this is the layer that sees every changed file. It needs no
program: CI has no ``platform.yaml``, so it reads the copy of the repo's map at
:data:`~otaman_core.owner_paths.ZONE_MAP_PATH`::

    python -m otaman_core.zone_check --check --base origin/main --branch "$HEAD_REF"

The map is read from the BASE ref, so a pull request cannot change the rules it
is judged by.

The copy is the repo entry of ``platform.yaml`` cut to what the rule needs
(:func:`render_zone_map` writes it, :func:`parse_zone_map` reads it)::

    owner: root-agent
    owner-paths:
      apps/web/**: web-agent
    shared-paths:
    - pnpm-lock.yaml
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from otaman_core.owner_paths import (
    ZONE_MAP_PATH,
    OwnerPathsError,
    RepoConfig,
    may_write,
    parse_platform_config,
    repo_agents,
)
from otaman_core.policy import resolve_branch_owner

_MAP_HEADER = "# Generated from platform.yaml by `otaman init`. Do not edit by hand.\n"


def render_zone_map(repo: RepoConfig) -> str:
    """The text of the zone-map copy for *repo*."""
    data: dict[str, object] = {"owner": repo.owner, "owner-paths": dict(repo.owner_paths)}
    if repo.shared_paths:
        data["shared-paths"] = list(repo.shared_paths)
    return _MAP_HEADER + yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def parse_zone_map(text: str) -> RepoConfig:
    """Read a zone-map copy. Raises :class:`OwnerPathsError` when unusable.

    To tell whether a copy is current, compare the parsed value with the
    platform.yaml entry, not the text.
    """
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise OwnerPathsError(f"zone map is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise OwnerPathsError("zone map must be a mapping")
    # Parsed by the platform.yaml loader, so both reject the same mistakes.
    return parse_platform_config({"repos": [{**data, "name": "repo", "path": ""}]}).repos[0]


@dataclass(frozen=True)
class ZoneVerdict:
    """The verdict on one pull request."""

    ok: bool
    reason: str
    #: The agent the branch names, or ``None`` for a human's branch.
    agent: str | None = None
    #: Files the agent may not change, with their owner.
    refused: dict[str, str] = field(default_factory=dict)
    #: Every owner touched, with the files (shared files are listed apart).
    zones: dict[str, list[str]] = field(default_factory=dict)
    shared: list[str] = field(default_factory=list)


def evaluate(repo: RepoConfig, branch: str, changed_paths: Iterable[str]) -> ZoneVerdict:
    """Decide whether *branch* may change *changed_paths* in *repo*. Pure: no I/O.

    When ``<type>/<owner>/<topic>`` names an agent of the map, each file must be
    in its zones or shared. Any other branch is a human's: the zones touched are
    listed and the check passes — the exception path for a change that has to
    cross zones at once.
    """
    named = resolve_branch_owner(branch)
    agent = named if named in repo_agents(repo) else None

    refused: dict[str, str] = {}
    zones: dict[str, list[str]] = {}
    shared: list[str] = []
    for path in changed_paths:
        decision = may_write(repo, path, agent)
        if decision.shared:
            shared.append(path)
        else:
            zones.setdefault(decision.owner, []).append(path)
        if agent is not None and repo.owner_paths and not decision.allowed:
            refused[path] = decision.owner

    def verdict(ok: bool, reason: str) -> ZoneVerdict:
        return ZoneVerdict(ok, reason, agent, refused, zones, shared)

    if not repo.owner_paths:
        return verdict(True, "the repo has no owner-paths")
    if agent is None:
        return verdict(True, f"branch {branch!r} names no agent of this repo")
    if refused:
        return verdict(False, f"{len(refused)} file(s) outside the zones of {agent}")
    return verdict(True, f"every file is in the zones of {agent} or shared")


# ---------------------------------------------------------------------------
# the command

_REFUSED = 3
_CANNOT_CHECK = 2


def _git(*args: str) -> str:
    import subprocess

    try:
        result = subprocess.run(
            ["git", *args], capture_output=True, encoding="utf-8", errors="replace", timeout=30
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise OwnerPathsError(f"git {args[0]} failed: {exc}") from exc
    if result.returncode != 0:
        detail = (result.stderr or "").strip().splitlines()
        why = detail[0] if detail else "unknown error"
        raise OwnerPathsError(f"git {args[0]} failed: {why}")
    return result.stdout


def _read_inputs(base: str, map_path: str, paths: list[str] | None) -> tuple[RepoConfig, list[str]]:
    """``(map, changed files)``; raises :class:`OwnerPathsError` when unreadable."""
    if paths is None:
        # --no-renames: moving a file out of another zone changes that zone too.
        diff = _git("diff", "--name-only", "--no-renames", "-z", f"{base}...HEAD", "--")
        paths = [p for p in diff.split("\0") if p]
        # ls-tree separates "the base has no map yet" (empty) from a git error.
        if _git("ls-tree", "--name-only", base, "--", map_path).strip():
            return parse_zone_map(_git("show", f"{base}:./{map_path}")), paths
    try:
        text = Path(map_path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise OwnerPathsError(f"cannot read the zone map {map_path}: {exc}") from exc
    return parse_zone_map(text), paths


def main(argv: list[str] | None = None) -> int:
    """``python -m otaman_core.zone_check --check --base <ref> --branch <name>``.

    Run from the repo root. Exit 0 pass, 3 refused, 2 could not check.
    """
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        prog="python -m otaman_core.zone_check",
        description="Check that a pull request from an agent stays inside its zones.",
    )
    parser.add_argument("--check", action="store_true", help="run the check (required)")
    parser.add_argument(
        "--base", default="origin/main", help="base ref to compare with (default: origin/main)"
    )
    parser.add_argument(
        "--branch", default=None, help="the pull request's branch (default: the current branch)"
    )
    parser.add_argument(
        "--map", dest="map_path", default=ZONE_MAP_PATH, help="zone map (default: %(default)s)"
    )
    parser.add_argument(
        "--paths",
        nargs="*",
        default=None,
        help="check these files against the map on disk instead of a git diff",
    )
    args = parser.parse_args(argv)

    if not args.check:
        parser.error("nothing to do — pass --check")

    try:
        branch = args.branch or _git("branch", "--show-current").strip()
        if not branch:
            raise OwnerPathsError("no branch name (detached HEAD) — pass --branch")
        repo, paths = _read_inputs(args.base, args.map_path, args.paths)
    except OwnerPathsError as exc:
        print(f"ERROR: zones not checked: {exc}", file=sys.stderr)
        return _CANNOT_CHECK

    verdict = evaluate(repo, branch, paths)
    if verdict.ok:
        print(f"zone check: OK — {verdict.reason}")
        if verdict.agent is None:
            for owner, files in sorted(verdict.zones.items()):
                print(f"  zone of {owner}: {', '.join(files)}")
            if verdict.shared:
                print(f"  shared: {', '.join(verdict.shared)}")
        return 0

    print(f"Refused — {verdict.reason}.", file=sys.stderr)
    for path, owner in sorted(verdict.refused.items()):
        print(f"  {path}  (owner: {owner})", file=sys.stderr)
    print(
        "  Ask the owner for the change over the bus, or open one pull request per zone.",
        file=sys.stderr,
    )
    return _REFUSED


__all__ = [
    "ZONE_MAP_PATH",
    "ZoneVerdict",
    "evaluate",
    "parse_zone_map",
    "render_zone_map",
]


if __name__ == "__main__":
    raise SystemExit(main())
