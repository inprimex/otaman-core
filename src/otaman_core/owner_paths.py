#!/usr/bin/env python3
"""owner-paths — per-path agent ownership inside a single repo (JTBD-48).

Monorepos partition ownership across agents via the ``owner-paths:`` block
on ``platform.yaml repos[]`` entries::

    repos:
      - name: my-monorepo
        owner: root-agent          # catch-all + root config
        owner-paths:
          "apps/web/**":     web-agent
          "apps/api/**":     api-agent
          "packages/shared/**": shared-agent
        shared-paths:              # any agent of this repo may change these
          - pnpm-lock.yaml

``path-ownership-enforcement`` turns the map from routing into enforcement:
:func:`may_write` answers "may this agent write this path" and
:func:`zone_owner_for_folder` answers "whose zone does a session started here
work in". ``shared-paths`` affects writing only, never routing.

This module defines the typed representation (:class:`RepoConfig`,
:class:`PlatformConfig`) and the resolution algorithm
(:func:`resolve_owner_for_path`, :func:`resolve_owners_for_paths`) consumed
by the bus dispatcher and CLI helpers.

Glob semantics are the ruled ones (shared-logic-single-home 1.4), homed here as
the ONE matcher every "who owns this path" surface consumes:

  - ``**`` crosses path segments; ``*`` and ``?`` match WITHIN one segment and
    never cross ``/`` (so ``*`` does not match ``a/b.py`` — that needs ``**``);
  - a wildcard-free pattern is a bare name: it matches that exact path OR its
    whole subtree (``src`` matches ``src`` and ``src/x.py`` — i.e. ``src/**``);
  - every pattern is anchored at the repo root (``src`` does NOT match
    ``foo/src/x.py``);
  - the specificity tie-break is by pattern length (longer pattern wins).
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Repo-relative path of the copy of a repo's zone map that CI reads. It always
#: belongs to the repo ``owner``, whatever the patterns say.
ZONE_MAP_PATH = ".github/otaman-zones.yaml"

# ---------------------------------------------------------------------------
# Dataclasses


@dataclass(frozen=True)
class RepoConfig:
    """A single ``repos[]`` entry from platform.yaml.

    ``owner_paths`` is empty when the repo isn't partitioned; the whole
    repo then belongs to ``owner``. When non-empty, paths matched by a
    glob route to that glob's agent; unmatched paths fall back to
    ``owner`` (the catch-all).
    """

    name: str
    owner: str
    owner_paths: dict[str, str] = field(default_factory=dict)
    path: str = ""  # repos[].path — the on-disk location relative to platform.yaml's dir
    #: ``shared-paths``: patterns any agent of the repo may write.
    shared_paths: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlatformConfig:
    """Minimal typed view of platform.yaml — only the bits owner-paths needs.

    Other top-level fields (specs, communication, git_host, etc.) stay in
    the JSON-Schema-validated raw dict; this dataclass is intentionally
    narrow so resolution code doesn't grow tendrils into unrelated
    sections of platform.yaml.
    """

    repos: list[RepoConfig] = field(default_factory=list)

    def get_repo(self, name: str) -> RepoConfig | None:
        """Return the :class:`RepoConfig` for ``name`` or None if absent."""
        for r in self.repos:
            if r.name == name:
                return r
        return None


class OwnerPathsError(ValueError):
    """Raised when ``owner_paths`` is structurally invalid.

    Distinct from JSON-Schema validation (which is enforced by
    ``validate_platform``) because this captures semantic constraints
    that schemas can't express cleanly — e.g., "every agent referenced
    in owner_paths must be declared elsewhere in platform.yaml".
    """


# ---------------------------------------------------------------------------
# Loader


def parse_platform_config(data: dict[str, Any]) -> PlatformConfig:
    """Build a :class:`PlatformConfig` from a parsed platform.yaml dict.

    Tolerant of missing/empty fields; structural type errors raise
    :class:`OwnerPathsError`. JSON-Schema validation should run separately.
    """
    repos_raw = data.get("repos") or []
    if not isinstance(repos_raw, list):
        raise OwnerPathsError(f"repos: expected a list, got {type(repos_raw).__name__}")

    repos: list[RepoConfig] = []
    for i, r in enumerate(repos_raw):
        if not isinstance(r, dict):
            raise OwnerPathsError(f"repos[{i}]: expected a mapping, got {type(r).__name__}")
        name = r.get("name")
        owner = r.get("owner")
        # Accept hyphenated and underscored forms; the schema canonical is hyphenated.
        owner_paths_raw = r.get("owner-paths")
        if owner_paths_raw is None:
            owner_paths_raw = r.get("owner_paths")

        # Strip identity-bearing fields: a padded ``owner: "  x  "`` otherwise
        # becomes an agent name with spaces, hence a bus stem with spaces, which
        # reaches no recipient (cli-agent 20260922T223409). Stripping at the parse
        # home fixes every downstream reader at once; whitespace-only is then
        # caught as empty below.
        if isinstance(name, str):
            name = name.strip()
        if isinstance(owner, str):
            owner = owner.strip()

        if not isinstance(name, str) or not name:
            raise OwnerPathsError(f"repos[{i}]: 'name' is required and must be a non-empty string")
        if not isinstance(owner, str) or not owner:
            raise OwnerPathsError(
                f"repos[{i}] {name!r}: 'owner' is required and must be a non-empty string"
            )

        owner_paths: dict[str, str] = {}
        if owner_paths_raw is None:
            pass  # no per-path overrides
        elif not isinstance(owner_paths_raw, dict):
            raise OwnerPathsError(
                f"repos[{i}] {name!r}: 'owner-paths' must be a mapping, got "
                f"{type(owner_paths_raw).__name__}"
            )
        else:
            for pattern, agent in owner_paths_raw.items():
                if not isinstance(pattern, str) or not pattern:
                    raise OwnerPathsError(
                        f"repos[{i}] {name!r}: owner-paths keys must be non-empty strings"
                    )
                if isinstance(agent, str):
                    agent = agent.strip()
                if not isinstance(agent, str) or not agent:
                    raise OwnerPathsError(
                        f"repos[{i}] {name!r}: owner-paths[{pattern!r}] must map "
                        "to a non-empty agent name"
                    )
                owner_paths[pattern] = agent

        shared_raw = r.get("shared-paths")
        if shared_raw is None:
            shared_raw = r.get("shared_paths")
        if shared_raw is None:
            shared_raw = []
        if not isinstance(shared_raw, list):
            raise OwnerPathsError(
                f"repos[{i}] {name!r}: 'shared-paths' must be a list, got "
                f"{type(shared_raw).__name__}"
            )
        if not all(isinstance(pattern, str) and pattern for pattern in shared_raw):
            raise OwnerPathsError(
                f"repos[{i}] {name!r}: shared-paths entries must be non-empty strings"
            )

        path_raw = r.get("path")
        path = path_raw if isinstance(path_raw, str) else ""

        repos.append(
            RepoConfig(
                name=name,
                owner=owner,
                owner_paths=owner_paths,
                path=path,
                shared_paths=tuple(shared_raw),
            )
        )

    return PlatformConfig(repos=repos)


def load_platform_config(platform_yaml_path: Path) -> PlatformConfig | None:
    """Read platform.yaml and return a :class:`PlatformConfig`.

    Returns ``None`` when the file is missing or unparseable. Structural
    errors in present data raise :class:`OwnerPathsError` so they surface
    at validation / startup time rather than silently routing messages to
    the wrong agent.
    """
    import yaml  # local import — keep module yaml-optional at import time

    if not platform_yaml_path.is_file():
        return None
    try:
        data = yaml.safe_load(platform_yaml_path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(data, dict):
        return None
    return parse_platform_config(data)


# ---------------------------------------------------------------------------
# Glob matching (the ruled semantics — shared-logic-single-home 1.4)


def _glob_to_regex(pat: str) -> str:
    """Anchored regex for a wildcard pattern: ``**`` crosses ``/``, ``*``/``?`` do not."""
    parts: list[str] = []
    i = 0
    while i < len(pat):
        if pat[i : i + 3] == "**/":
            parts.append("(?:.*/)?")  # `**/foo` also matches `foo` at the root
            i += 3
        elif pat[i : i + 2] == "**":
            parts.append(".*")  # crosses segments
            i += 2
        elif pat[i] == "*":
            parts.append("[^/]*")  # within one segment
            i += 1
        elif pat[i] == "?":
            parts.append("[^/]")  # one char, not `/`
            i += 1
        else:
            parts.append(re.escape(pat[i]))
            i += 1
    return "^" + "".join(parts) + "$"


def path_matches(path: str, pattern: str) -> bool:
    """Whether *path* is owned by *pattern* under the ruled owner-paths semantics.

    The single matcher every "who owns this path" surface consumes (the console,
    ``whoami --for-path``, the bus dispatcher, spec_critique_dispatch). Both
    arguments are repo-relative POSIX paths; matching is anchored at the repo
    root:

      - a WILDCARD-FREE pattern is a bare name — it matches that exact path or
        its whole subtree (``src`` → ``src`` and ``src/x.py``; the ruled
        "bare directory means ``<dir>/**``"), and nothing at another depth
        (``src`` does NOT match ``foo/src/x.py``);
      - a pattern with ``*``/``?``/``**`` is matched as an anchored glob where
        ``*``/``?`` stay within one segment and only ``**`` crosses ``/`` (so
        ``*`` does NOT match ``a/b.py``).

    A consequence worth knowing when migrating a pattern set: ``<dir>/**`` owns
    the subtree but NOT ``<dir>`` itself (``apps/web/**`` matches ``apps/web/x``
    but not ``apps/web``); the bare name ``apps/web`` owns both. Each spelling
    means exactly one thing.
    """
    norm = path.strip("/").replace("\\", "/")
    pat = pattern.strip("/").replace("\\", "/")
    if not pat:
        return False
    if not any(ch in pat for ch in "*?"):
        # Bare name: the exact path, or its subtree.
        return norm == pat or norm.startswith(f"{pat}/")
    return re.match(_glob_to_regex(pat), norm) is not None


# ---------------------------------------------------------------------------
# Resolution


def resolve_owner_for_path(
    platform: PlatformConfig,
    repo_name: str,
    path: str,
) -> str:
    """Return the agent that owns ``path`` within ``repo_name``.

    Algorithm:
      1. Look up the :class:`RepoConfig` for ``repo_name``; raise
         :class:`ValueError` if absent (caller must know the repo exists).
      2. For each glob in ``owner_paths``, check if ``path`` matches.
      3. Among matching globs, the most specific (longest pattern string)
         wins. Ties (equal length, both match) resolve to whichever was
         declared first — Python dict iteration order preserves this.
      4. If no glob matches, fall back to the repo's catch-all ``owner``.
    """
    repo = platform.get_repo(repo_name)
    if repo is None:
        raise ValueError(f"repo {repo_name!r} not in platform.yaml")

    best: tuple[int, str] | None = None
    for pattern, agent in repo.owner_paths.items():
        if path_matches(path, pattern):
            specificity = len(pattern)
            if best is None or specificity > best[0]:
                best = (specificity, agent)
    # Defensive strip too (a RepoConfig built directly, not via parse): an owner
    # with surrounding whitespace becomes a bus stem with spaces that reaches no
    # recipient. parse_platform_config already strips; this covers other callers.
    return (best[1] if best else repo.owner).strip()


def _has_own_folder(pattern: str) -> bool:
    """Whether *pattern* names a folder a session could be started in.

    ``**/*.sql`` or ``*.md`` own files but name no folder.
    """
    pat = pattern.strip("/").replace("\\", "/")
    if not any(ch in pat for ch in "*?"):
        return True
    return any(not any(ch in seg for ch in "*?") for seg in pat.split("/")[:-1])


#: A file name no real pattern spells, standing for "a file directly in it".
_ANY_FILE = "\x01"


def zone_owner_for_folder(repo: RepoConfig, folder: str) -> str:
    """The agent a session started in *folder* of *repo* acts as.

    *folder* is repo-relative (``""`` or ``"."`` is the repo root). A folder is
    inside a zone when a file directly in it would be, so ``apps/web`` belongs
    to ``apps/web/**`` — which does not own the NAME ``apps/web``
    (:func:`path_matches` is unchanged). A pattern with no folder of its own is
    never a place to start a session. Anywhere else: the repo ``owner``.
    """
    rel = folder.replace("\\", "/").strip("/")
    probe = _ANY_FILE if rel in ("", ".") else f"{rel}/{_ANY_FILE}"
    best: tuple[int, str] | None = None
    for pattern, agent in repo.owner_paths.items():
        if _has_own_folder(pattern) and path_matches(probe, pattern):
            if best is None or len(pattern) > best[0]:
                best = (len(pattern), agent)
    return (best[1] if best else repo.owner).strip()


def repo_agents(repo: RepoConfig) -> set[str]:
    """The agents of *repo*: its owner and every zone owner."""
    return {repo.owner, *repo.owner_paths.values()}


@dataclass(frozen=True)
class WriteDecision:
    """The answer of :func:`may_write`, with what a refusal needs to say."""

    allowed: bool
    path: str  # normalized, repo-relative
    owner: str  # who owns the path by the map ("" when outside the repo)
    shared: bool = False


def may_write(repo: RepoConfig, path: str, agent: str | None) -> WriteDecision:
    """May *agent* write *path* (repo-relative) in *repo*?

    The one rule the write guard and the pull-request check share:

    - the owner of the path by :func:`resolve_owner_for_path` may write it;
    - in a partitioned repo, a path in ``shared-paths`` may be written by any
      agent of the repo (shared wins over a zone, whatever the pattern length);
    - :data:`ZONE_MAP_PATH` belongs to the repo owner regardless of patterns.

    A repo without ``owner-paths`` belongs to its ``owner``, as before. ``..``
    is collapsed before matching, so ``apps/web/../api/x`` is judged as
    ``apps/api/x``; a path that leaves the repo is refused.
    """
    norm = posixpath.normpath(path.replace("\\", "/").lstrip("/"))
    if norm == ".":
        norm = ""
    if norm == ".." or norm.startswith("../"):
        return WriteDecision(False, norm, "")

    is_map = norm.casefold() == ZONE_MAP_PATH.casefold()
    owner = repo.owner.strip()
    if not is_map:
        owner = resolve_owner_for_path(PlatformConfig(repos=[repo]), repo.name, norm)
    shared = (
        not is_map
        and bool(repo.owner_paths)
        and any(path_matches(norm, pattern) for pattern in repo.shared_paths)
    )
    allowed = bool(agent) and (agent == owner or (shared and agent in repo_agents(repo)))
    return WriteDecision(allowed, norm, owner, shared)


def _enclosing_repo(
    platform: PlatformConfig,
    target: Path,
    project_root: Path,
) -> tuple[RepoConfig, str] | None:
    """``(repo, repo-relative path)`` for the first repo whose on-disk ``path``
    encloses the absolute *target*, or ``None``."""
    for repo in platform.repos:
        if not repo.path:
            continue
        repo_abs = (project_root / repo.path).resolve()
        if target == repo_abs:
            return repo, ""
        try:
            return repo, target.relative_to(repo_abs).as_posix()
        except ValueError:
            continue  # target not inside this repo
    return None


def locate_in_repos(
    platform: PlatformConfig,
    path: Path,
    project_root: Path,
) -> tuple[RepoConfig, str] | None:
    """Which declared repo *path* belongs to, and where inside it.

    In a linked git worktree of a PARTITIONED repo the answer is the path inside
    the worktree, applied to that repo — also when the worktree sits inside the
    repo folder. For other repos: the enclosing repo, else (a worktree sibling)
    the repo of the worktree's main tree.
    """
    from otaman_core._resolve import resolve_worktree_main, worktree_equivalent

    target = path.resolve()
    mapped = worktree_equivalent(target)
    if mapped is not None:
        equivalent, top = mapped
        declared = any(r.path and (project_root / r.path).resolve() == top for r in platform.repos)
        hit = _enclosing_repo(platform, equivalent, project_root)
        if hit is not None and hit[0].owner_paths and not declared:
            return hit

    hit = _enclosing_repo(platform, target, project_root)
    if hit is not None:
        return hit
    # Direct miss: a linked worktree git does not vouch for both ways. Resolve
    # via the main working tree, as the repo root.
    main = resolve_worktree_main(path)
    if main is not None:
        return _enclosing_repo(platform, main.resolve(), project_root)
    return None


def resolve_owner_for_cwd(
    platform: PlatformConfig,
    cwd: Path,
    project_root: Path,
) -> str | None:
    """Map a filesystem ``cwd`` to its owning agent via the platform ownership map.

    Finds the ``repos[]`` entry whose ``path`` (resolved relative to
    ``project_root`` — the directory containing platform.yaml) encloses ``cwd``
    and returns the zone owner of that folder
    (:func:`zone_owner_for_folder`; the catch-all ``owner`` outside every zone).
    Returns ``None`` when no repo encloses ``cwd`` (caller decides). Repos with
    no ``path`` are skipped.

    **Worktree awareness.** A git worktree lives OUTSIDE the repo's on-disk
    ``path`` — it is a sibling directory — so a session inside one matches no
    repo directly. Rather than return ``None`` (which lets the caller fall
    through to a possibly-stale ``OTAMAN_AGENT``, the very case cwd-ownership is
    authoritative to prevent), it is resolved through the worktree's MAIN
    working tree (:func:`locate_in_repos`).
    """
    hit = locate_in_repos(platform, cwd, project_root)
    return zone_owner_for_folder(*hit) if hit is not None else None


def resolve_owners_for_paths(
    platform: PlatformConfig,
    repo_name: str,
    paths: list[str],
) -> dict[str, str]:
    """Multi-path variant: ``{path: owner_agent}`` for each path.

    Callers reduce the unique value set to build cc: recipients for
    multicast dispatch. Empty ``paths`` returns an empty dict.
    """
    return {p: resolve_owner_for_path(platform, repo_name, p) for p in paths}


# ---------------------------------------------------------------------------
# Validation


@dataclass(frozen=True)
class OwnerPathsIssue:
    """One validation finding from :func:`validate_owner_paths`."""

    severity: str  # "error" | "warning"
    repo: str
    message: str


def validate_owner_paths(
    platform: PlatformConfig,
    known_agents: set[str],
) -> list[OwnerPathsIssue]:
    """Check every repo's owner_paths block.

    Reports:
      - ERROR for any agent referenced in owner_paths that isn't in
        ``known_agents``.
      - WARNING for ``shared-paths`` on a repo without ``owner-paths``
        (it has no effect there).
      - WARNING for overlapping globs of equal specificity (same length).
        Phase 1 tie-break is "first declared wins", but operators should
        know the overlap exists.

    Phase 1 does NOT validate glob syntax (the matcher is tolerant).
    Operators using exotic patterns get surprising matches; that's a
    Phase 2 improvement if it bites.
    """
    issues: list[OwnerPathsIssue] = []
    for repo in platform.repos:
        if not repo.owner_paths:
            if repo.shared_paths:
                issues.append(
                    OwnerPathsIssue(
                        severity="warning",
                        repo=repo.name,
                        message="shared-paths has no effect without owner-paths",
                    )
                )
            continue

        # Unknown-agent check
        for pattern, agent in repo.owner_paths.items():
            if agent not in known_agents:
                issues.append(
                    OwnerPathsIssue(
                        severity="error",
                        repo=repo.name,
                        message=(
                            f"owner-paths[{pattern!r}] references unknown agent "
                            f"{agent!r}; declare it in platform.yaml agents: first"
                        ),
                    )
                )

        # Overlap check — equal-length patterns where one matches the other's
        # example path are ambiguous. We use the pattern itself as a probe.
        patterns = list(repo.owner_paths.keys())
        for i, p1 in enumerate(patterns):
            for p2 in patterns[i + 1 :]:
                if len(p1) != len(p2):
                    continue
                # Use a representative path: strip glob chars from p1.
                probe = p1.replace("**", "x").replace("*", "x").replace("?", "x")
                if path_matches(probe, p1) and path_matches(probe, p2):
                    issues.append(
                        OwnerPathsIssue(
                            severity="warning",
                            repo=repo.name,
                            message=(
                                f"owner-paths patterns {p1!r} and {p2!r} have equal "
                                f"specificity and both match {probe!r}; first wins"
                            ),
                        )
                    )
    return issues


__all__ = [
    "ZONE_MAP_PATH",
    "OwnerPathsError",
    "OwnerPathsIssue",
    "PlatformConfig",
    "RepoConfig",
    "WriteDecision",
    "load_platform_config",
    "locate_in_repos",
    "may_write",
    "parse_platform_config",
    "path_matches",
    "repo_agents",
    "resolve_owner_for_cwd",
    "resolve_owner_for_path",
    "resolve_owners_for_paths",
    "validate_owner_paths",
    "zone_owner_for_folder",
]
