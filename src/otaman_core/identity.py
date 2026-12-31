"""Canonical agent-identity resolution for ownership ENFORCEMENT decisions.

F013 fix (security GAP finding, 2026-07-04): prior to this module, identity
for enforcement was resolved independently by three separately-maintained
implementations — otaman-cli's ``identity.py``, otaman-plugin's
``_resolve.sh`` PreToolUse hook, and otaman-plugin's ``bus_server.py`` MCP
tool — all reimplementing the same priority chain. That drift already caused
a real incident (the MCP resolver misattributing every ``otaman_send`` call
to ``plugin-agent`` regardless of actual caller, 2026-06-08). Going forward,
CLI, hooks, and MCP tools should all resolve enforcement-grade identity
through this module (directly in Python, or via a thin CLI wrapper for
non-Python callers like the Bash hook) instead of re-deriving the chain.

This is deliberately **narrower** than the general identity-resolution chain
used for CLI convenience/display (``otaman whoami``, explicit ``--agent``
flags, the ``OTAMAN_AGENT`` env var) — enforcement decisions ("can this
session write to this path?") must not trust signals any agent's own tool
calls can freely set. Two signals are excluded here even though they remain
valid for display elsewhere:

- ``OTAMAN_AGENT`` environment variable — an ordinary process env var; an
  agent's own Bash tool call can set it to claim any identity.
- ``.agents/current-agent`` — a single global mutable file shared across all
  concurrent agent sessions in the project; any session can overwrite it,
  and its value says nothing about which session/repo is actually asking.

Only the per-directory ``.otaman`` ``agent:`` marker (see
:func:`otaman_core._resolve.read_agent`) is honored here. It is still
self-asserted text — a session with write access to a directory could plant
a false marker there — but it is scoped to a specific repo path rather than
global process state, and planting a false one requires the agent to have
already written into that specific directory. This narrows the spoofing
surface; it does not eliminate it. True unforgeability would need identity
bound to which repo/worktree a session actually launched into, at the
Claude Code harness/session-launch level — out of scope for this module,
flagged as a follow-on.

**Partitioned repos** (``path-ownership-enforcement``). In a repo that declares
``owner-paths`` several agents share one tree and one root marker, so the marker
cannot name them. There the ownership map does: a session acts as the owner of
the zone its START folder is in (:func:`~otaman_core.owner_paths.zone_owner_for_folder`).
``platform.yaml`` is a file under the structural commit guard, not process state,
so this stays within the rule above.

Every enforcement resolution is appended to a JSONL audit log at
``<otaman-root>/.agents/audit/identity-resolutions.jsonl`` so spoofing
attempts are at least detectable after the fact, even where not prevented.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from otaman_core._resolve import (
    find_maestro_root,
    find_map_roots,
    read_agent,
    worktree_equivalent,
)
from otaman_core.owner_paths import (
    OwnerPathsError,
    RepoConfig,
    load_platform_config,
    locate_in_repos,
    resolve_owner_for_cwd,
    zone_owner_for_folder,
)

_AUDIT_LOG_RELATIVE_PATH = Path(".agents") / "audit" / "identity-resolutions.jsonl"


@dataclass(frozen=True)
class EnforcementIdentity:
    """Result of an enforcement-grade identity resolution."""

    agent: str | None  # resolved agent name, or None if unresolved
    #: "dotoman-marker" | "unresolved" | "owner-paths:start-folder" |
    #: "owner-paths:cwd" (start folder unknown) | "dotoman-marker:map-unreadable"
    #: | "unresolved:map-unreadable"
    source: str
    cwd: str  # the directory the resolution was performed from
    start_folder: str | None = None  # the session's start folder, when given


@dataclass(frozen=True)
class ZoneLocation:
    """A path inside a partitioned repo."""

    root: Path  # the program root whose platform.yaml declares the repo
    repo: RepoConfig
    path: str  # repo-relative POSIX path; "" is the repo root


def locate_zone(path: Path, *, project_root: Path | None = None) -> ZoneLocation | None:
    """Where *path* (folder or file, existing or not) sits in a partitioned repo.

    ``None`` when no repo with ``owner-paths`` encloses it. Worktrees resolve to
    the path inside the worktree. Without ``project_root`` the map is found
    through markers, never through the environment
    (:func:`~otaman_core._resolve.find_map_roots`).

    Raises :class:`~otaman_core.owner_paths.OwnerPathsError` when no answer was
    found and a ``platform.yaml`` on the way could not be read — "cannot tell"
    is not "not partitioned".

    For a write guard: ``may_write(zone.repo, zone.path, agent)``.
    """
    target = path.resolve()
    if project_root is not None:
        roots = [project_root.resolve()]
    else:
        mapped = worktree_equivalent(target)
        roots = find_map_roots(mapped[0]) if mapped else []
        roots = roots or find_map_roots(target)

    unreadable: str | None = None
    for root in roots:
        config = root / "platform.yaml"
        try:
            platform = load_platform_config(config)
        except ValueError as exc:  # OwnerPathsError, or a file that is not UTF-8
            unreadable = f"{config}: {exc}"
            continue
        if platform is None:
            if config.is_file():
                unreadable = f"{config} could not be read"
            continue
        hit = locate_in_repos(platform, target, root)
        if hit is not None:
            repo, rel = hit
            return ZoneLocation(root, repo, rel) if repo.owner_paths else None
    if unreadable:
        raise OwnerPathsError(unreadable)
    return None


def resolve_enforcement_identity(
    cwd: Path | None = None,
    *,
    start_folder: Path | None = None,
) -> EnforcementIdentity:
    """Resolve agent identity for an ownership-enforcement decision.

    ``start_folder`` is the folder the session started in, when the caller knows
    it. In a partitioned repo it decides, so a session that moves to another
    zone stays who it was; where it is unknown, ``cwd`` is used and the source
    says so. Outside partitioned repos the ``.otaman`` marker decides, as
    before. See the module docstring for what is and is not trusted here.
    Always appends the resolution outcome to the audit trail before returning,
    regardless of whether an identity was found.
    """
    resolved_cwd = (cwd or Path.cwd()).resolve()
    start = start_folder.resolve() if start_folder is not None else None
    decides = start or resolved_cwd

    zone: ZoneLocation | None = None
    unreadable = False
    try:
        zone = locate_zone(decides)
        # A session started elsewhere that moved INTO a partitioned repo keeps
        # the identity of where it started.
        moved_in = start is not None and zone is None and locate_zone(resolved_cwd) is not None
    except OwnerPathsError:
        unreadable, moved_in = True, False

    if zone is not None:
        agent: str | None = zone_owner_for_folder(zone.repo, zone.path)
        source = "owner-paths:start-folder" if start is not None else "owner-paths:cwd"
    else:
        agent = read_agent(start if moved_in and start is not None else resolved_cwd)
        source = "dotoman-marker" if agent else "unresolved"
        if unreadable:
            source = f"{source}:map-unreadable"

    result = EnforcementIdentity(
        agent=agent,
        source=source,
        cwd=str(resolved_cwd),
        start_folder=str(start) if start is not None else None,
    )
    _append_audit_entry(result, zone.root if zone is not None else None)
    return result


def _append_audit_entry(result: EnforcementIdentity, root: Path | None = None) -> None:
    """Best-effort append to the identity-resolution audit log.

    Failures to write the audit log (read-only filesystem, no otaman root
    found, etc.) must never block the caller's enforcement decision — this
    is a detective control, not a preventive one.
    """
    root = root or find_maestro_root(Path(result.cwd))
    if root is None:
        return
    audit_path = root / _AUDIT_LOG_RELATIVE_PATH
    try:
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "timestamp": datetime.now(UTC).isoformat(),
            "agent": result.agent,
            "source": result.source,
            "cwd": result.cwd,
        }
        if result.start_folder is not None:
            entry["start_folder"] = result.start_folder
        with open(audit_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except OSError:
        pass


def _is_partitioned(folder: Path, project_root: Path | None) -> bool:
    try:
        if locate_zone(folder, project_root=project_root) is not None:
            return True
        if project_root is None:
            root = find_maestro_root(folder)
            return root is not None and locate_zone(folder, project_root=root) is not None
    except OwnerPathsError:
        return False  # the caller's own map load reports it
    return False


def resolve_agent_identity(
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    *,
    project_root: Path | None = None,
    start_folder: Path | None = None,
) -> str | None:
    """Resolve the acting agent's DISPLAY / session identity (team-mode B1).

    The single shared session-identity resolver — one kernel implementation
    cli, bridge, plugin, and runner all consume (no per-repo copies, no F013
    drift). Two signals, with **cwd-ownership AUTHORITATIVE**:

    1. **cwd-ownership** via the platform.yaml ownership map
       (:func:`otaman_core.owner_paths.resolve_owner_for_cwd`). If ``cwd``
       resolves to an owner, that owner wins — even when ``OTAMAN_AGENT`` is set
       to something else. A poisoned or stale env var cannot override the real
       owner of the directory the session is actually in.
    2. **OTAMAN_AGENT** (process env), applied ONLY when ``cwd`` is not owned
       (unresolved) — process-scoped, subordinate to cwd-ownership.

    No ``.agents/current-agent`` and no ``.otaman`` marker reads — both retired
    by Roman's B1 amendment. Returns the agent name, or ``None`` when neither
    signal resolves (the caller decides what unresolved means).

    ``env`` defaults to ``os.environ``; inject a mapping for tests. ``project_root``
    (the directory containing platform.yaml) is auto-discovered from ``cwd`` when
    omitted.

    ``start_folder`` is the folder the session started in. When it or ``cwd`` is
    in a partitioned repo, the start folder is resolved instead of ``cwd``, so
    changing folder does not change who is acting.

    This is distinct from :func:`resolve_enforcement_identity`, which never
    reads the environment and is audited for ownership-ENFORCEMENT decisions.
    """
    resolved_cwd = (cwd or Path.cwd()).resolve()
    if start_folder is not None:
        start = start_folder.resolve()
        if _is_partitioned(start, project_root) or _is_partitioned(resolved_cwd, project_root):
            resolved_cwd = start

    # In a partitioned repo the marker-found map comes first, as for enforcement.
    try:
        zone = locate_zone(resolved_cwd, project_root=project_root)
    except OwnerPathsError:
        zone = None  # the load below reports it, as before
    if zone is not None:
        return zone_owner_for_folder(zone.repo, zone.path)

    root = project_root or find_maestro_root(resolved_cwd)

    cwd_owner: str | None = None
    if root is not None:
        platform = load_platform_config(root / "platform.yaml")
        if platform is not None:
            cwd_owner = resolve_owner_for_cwd(platform, resolved_cwd, root)
    if cwd_owner:
        return cwd_owner

    environ = env if env is not None else os.environ
    env_agent = (environ.get("OTAMAN_AGENT") or "").strip()
    return env_agent or None
