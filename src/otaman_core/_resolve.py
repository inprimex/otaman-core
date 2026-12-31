"""Shared otaman workspace root resolution for all Python scripts.

Resolution chain (first match wins):
1. .otaman (preferred) or .maestro (legacy: removed at 1.0) marker file in start dir or ancestors
2. OTAMAN_ROOT (preferred) or MAESTRO_ROOT (legacy: removed at 1.0) environment variable
3. Walk-up fallback: look for platform.yaml or .agents/ (legacy/monorepo compat)

Also exposes expand_config_dir() for per-shell tilde / env-var expansion of
account config_dir paths declared in launch-settings.yaml.
"""

from __future__ import annotations

import os
import tempfile
import warnings as _warnings
from pathlib import Path

#: Env sentinel set by the otaman_core.testing isolation primitive. When
#: present, root resolution refuses to return any path outside the OS tmp
#: tree — a leaky test suite can never touch a live bus (bus-test-isolation).
TEST_MODE_ENV = "OTAMAN_TEST_MODE"


class RootResolutionError(RuntimeError):
    """Root resolution refused a result rather than returning a dangerous root.

    Raised when the ``OTAMAN_ROOT`` / ``MAESTRO_ROOT`` env step points at a
    non-program root (org-level path or bare ``.agents`` dir), or when
    ``OTAMAN_TEST_MODE`` is set and resolution would return a root outside
    the OS tmp tree. The message always names the offending variable/path.
    """


def _under_os_tmp(path: Path) -> bool:
    """True if *path* resolves inside the OS temp tree (tempfile.gettempdir())."""
    tmp = Path(tempfile.gettempdir()).resolve()
    try:
        path.resolve().relative_to(tmp)
        return True
    except ValueError:
        return False


def _enforce_test_sentinel(result: Path | None) -> Path | None:
    """Under OTAMAN_TEST_MODE, refuse any resolved root outside the OS tmp tree.

    Fails loudly rather than letting a leaky suite fall through to a real
    marker/env/walk-up root. A ``None`` result (nothing resolved) is fine.
    """
    if result is not None and os.environ.get(TEST_MODE_ENV) and not _under_os_tmp(result):
        raise RootResolutionError(
            f"{TEST_MODE_ENV} is set but root resolution returned {result}, "
            f"outside the OS tmp tree ({tempfile.gettempdir()}). Refusing to "
            "touch a real bus in test mode — adopt otaman_core.testing.isolate_bus."
        )
    return result


# Shells that resolve paths on a different host (remote / different userspace)
# from the Python interpreter. For these, we emit POSIX-style paths and defer
# tilde / env expansion to the target shell.
_DEFERRED_SHELLS = frozenset({"wsl", "ssh"})

# Shells that speak native Windows paths.
_WINDOWS_SHELLS = frozenset({"powershell", "pwsh", "cmd"})

# Known fields in marker files. Unknown `key:` lines fall through to
# bare-path handling, which preserves support for Windows absolute paths
# (e.g. ``C:/work/my-otaman``) that happen to contain a colon.
#
# .otaman marker supports two shapes:
#
#   Shape (a) — regular file (most repos):
#     otaman_root: ../otaman-meta   # path to the meta directory
#     agent: core-agent             # optional: owner agent identity for this repo
#
#   Shape (b) — directory (used by otaman-meta itself to avoid a file/dir collision):
#     .otaman/agent                 # single-line text file; content is the agent name
#
# Shape (b) identity is NOT parsed by parse_marker_fields(); use read_agent() instead.
_KNOWN_MARKER_FIELDS = frozenset(
    {"otaman_root", "maestro_root", "expected_account", "agent"}
)  # legacy: maestro_root retained for one minor release

# Keys emitted at most once per interpreter process, keyed by a unique channel string.
_warned: set[str] = set()


def _warn_once(key: str, message: str, category: type = DeprecationWarning) -> None:
    """Emit *category* warning with *message* at most once per process per *key*."""
    if key not in _warned:
        _warned.add(key)
        _warnings.warn(message, category, stacklevel=3)


def _has_explicit_maestro_root(marker_path: Path) -> bool:
    """Return True if marker file has an explicit ``maestro_root:`` key line.

    Distinguishes intentional ``maestro_root: <path>`` key usage from bare-path
    lines (which are silently mapped to the ``maestro_root`` key internally).
    """
    try:
        text = marker_path.read_text(encoding="utf-8")
    except OSError:
        return False
    return any(line.strip().startswith("maestro_root:") for line in text.splitlines())


#: File in ``~/.otaman/`` listing the folders outside home that may hold a program.
ALLOWED_ROOTS_FILE = "allowed-roots"


def _allowed_roots(home: Path) -> list[Path]:
    """Folders outside *home* the user has allowed programs to live in.

    Read from ``~/.otaman/allowed-roots``: one absolute folder per line, blank
    lines and ``#`` comments ignored, ``~/`` expanded. No file means no extra
    folders, so the home-only rule is unchanged unless the user opts in.

    The list is deliberately not readable from anywhere a repository controls
    (marker, ``platform.yaml``, environment): a cloned repo must not be able to
    approve its own location. An entry that would cover a whole drive or the
    home directory itself is refused, because it would switch the check off.
    """
    path = home / ".otaman" / ALLOWED_ROOTS_FILE
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    # Windows PowerShell 5.1 writes UTF-16 for `>` and a UTF-8 BOM for utf8.
    encoding = "utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        text = raw.decode(encoding)
    except UnicodeDecodeError:
        _warn_once(
            f"allowed-roots:{path}",
            f"{path} is not readable text; no folder outside $HOME is allowed",
            UserWarning,
        )
        return []

    roots: list[Path] = []
    resolved_home = home.resolve()
    for line in text.splitlines():
        entry = line.strip().strip("\"'")
        if not entry or entry.startswith("#"):
            continue
        folder = home / entry[2:] if entry.startswith(("~/", "~\\")) else Path(entry)
        if not folder.is_absolute():
            reason = "is not an absolute path"
        else:
            folder = folder.resolve()
            if folder != folder.parent and not resolved_home.is_relative_to(folder):
                roots.append(folder)
                continue
            reason = "is too broad (a whole drive, or a parent of $HOME)"
        _warn_once(
            f"allowed-roots:{path}:{entry}",
            f"{path}: entry {entry!r} {reason}; ignored",
            UserWarning,
        )
    return roots


def _safe_marker_path(rel: str, marker: Path) -> bool:
    """Return False and warn if *rel* from *marker* is unsafe.

    Rejects paths with more than 3 ``..`` components (traversal bound) or that
    resolve to a location outside both the user's home directory and the folders
    listed in ``~/.otaman/allowed-roots`` (see :func:`_allowed_roots`).
    """
    dotdot_count = sum(1 for p in Path(rel).parts if p == "..")
    if dotdot_count > 3:
        _warn_once(
            f"traversal:{marker}:{rel}",
            f"Marker at {marker} contains path with {dotdot_count} '..' levels: {rel!r}; rejected for security",  # noqa: E501
            UserWarning,
        )
        return False
    candidate = (marker.parent / rel).resolve()
    home = Path.home()
    if candidate.is_relative_to(home):
        return True
    if any(candidate.is_relative_to(root) for root in _allowed_roots(home)):
        return True
    _warn_once(
        f"outside-home:{marker}:{rel}",
        f"Marker at {marker} resolves outside $HOME ({home}): {candidate}; rejected for security. "
        f"To allow it, add the program's folder to {home / '.otaman' / ALLOWED_ROOTS_FILE}",
        UserWarning,
    )
    return False


def is_program_root(directory: Path) -> bool:
    """True when *directory* is a PROGRAM meta, not merely a folder with a config.

    A ``platform.yaml`` carrying a ``project`` key AND an ``.agents/bus/``
    beside it. Both halves are load-bearing and neither alone is enough —
    measured on this fleet (cli-agent's report 20261227T101752):

    ==========================  ============  =========  ===========  =======
    directory                   platform.yaml  project    .agents/     bus/
    ==========================  ============  =========  ===========  =======
    otaman-meta                 yes            True       yes          YES
    otaman-meta/launcher        yes            True       no           no
    otaman-deploy               yes            True       yes          no
    otaman-core                 no             -          yes          no
    ==========================  ============  =========  ===========  =======

    ``project`` does not discriminate: the self-contained copy ``init`` writes
    into ``launcher/`` carries it too (otaman-cli generator.py:138,
    otaman-init-dev-scaffold amendment #1), so that copy is a config without a
    program.

    ``.agents/`` alone does not discriminate either, which is why this requires
    ``.agents/bus/``: otaman-deploy has a gitignored ``.agents/audit/`` and
    otaman-core an ``.agents/status/`` — runtime strays, not buses. A predicate
    testing only ``.agents/`` answers True for otaman-deploy, which is exactly
    the "repo that merely ships its own platform.yaml" case it is meant to
    reject.
    """
    platform = directory / "platform.yaml"
    if not platform.is_file() or not (directory / ".agents" / "bus").is_dir():
        return False
    try:
        import yaml

        data = yaml.safe_load(platform.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - an unparseable config is not a program root
        return False
    return bool(isinstance(data, dict) and data.get("project"))


def find_maestro_root(
    start: Path | None = None,
) -> Path | None:  # legacy: renamed find_otaman_root at 1.0
    """Find the otaman workspace root directory.

    Tries the standard resolution chain (marker file → OTAMAN_ROOT/
    MAESTRO_ROOT env → walk-up) from the given path. If that fails and
    the path is inside a linked git worktree, retries from the worktree's
    main repo — where ``.otaman`` / ``.maestro`` (legacy: removed at 1.0) markers live.

    Args:
        start: Directory to start searching from. Defaults to cwd.

    Returns:
        Resolved absolute path to the otaman root, or None if not found.
    """
    origin = (start or Path.cwd()).resolve()

    direct = _find_maestro_root_from(origin)
    if direct is not None:
        return _enforce_test_sentinel(direct)

    # Worktrees don't usually carry their own marker; resolve to the
    # main repo's working tree and retry the chain from there.
    main = resolve_worktree_main(origin)
    if main is not None:
        return _enforce_test_sentinel(_find_maestro_root_from(main))

    return None


def _find_maestro_root_from(origin: Path) -> Path | None:  # legacy: renamed at 1.0
    """Run the marker → env → walk-up chain starting from ``origin``.

    Internal helper for :func:`find_maestro_root`. Returns the resolved
    otaman root or ``None`` on no match.
    """
    # 1. .otaman (preferred) or .maestro (legacy: removed at 1.0) marker file — walk up
    current = origin
    while current != current.parent:
        marker = current / ".otaman"
        if not marker.is_file():
            legacy_marker = current / ".maestro"  # legacy: .maestro fallback removed at 1.0
            if legacy_marker.is_file():
                _warn_once(
                    f"legacy-marker:{legacy_marker}",
                    f"Found legacy '.maestro' marker at {legacy_marker}; "  # legacy: deprecation warning for .maestro marker  # noqa: E501
                    "rename to '.otaman' before otaman-core 1.0",
                )
                marker = legacy_marker
        if marker.is_file():
            fields = parse_marker_fields(marker)
            rel = fields.get("otaman_root") or fields.get(
                "maestro_root"
            )  # legacy: maestro_root fallback
            if rel:
                if "otaman_root" not in fields and _has_explicit_maestro_root(marker):
                    _warn_once(
                        f"legacy-field:{marker}",
                        f"Marker at {marker} uses legacy 'maestro_root:' field; "  # legacy: maestro_root field deprecated  # noqa: E501
                        "rename to 'otaman_root:' before otaman-core 1.0",
                    )
                if not _safe_marker_path(rel, marker):
                    current = current.parent
                    continue
                candidate = (current / rel).resolve()
                if (candidate / "platform.yaml").exists() or (candidate / ".agents").is_dir():
                    return candidate
        current = current.parent

    # 2. OTAMAN_ROOT (preferred) or MAESTRO_ROOT (legacy: removed at 1.0) env variable
    otaman_env = os.environ.get("OTAMAN_ROOT", "").strip()
    maestro_env = os.environ.get("MAESTRO_ROOT", "").strip()  # legacy: MAESTRO_ROOT removed at 1.0
    if otaman_env and maestro_env:
        _warn_once(
            "maestro-root-ignored",  # legacy: internal key for MAESTRO_ROOT-ignored warning
            "MAESTRO_ROOT is set but OTAMAN_ROOT takes precedence; "  # legacy: warning for ignored MAESTRO_ROOT  # noqa: E501
            "MAESTRO_ROOT will be removed in otaman-core 1.0",
        )
        env_root = otaman_env
    elif maestro_env:
        _warn_once(
            "maestro-root-deprecated",  # legacy: internal key for MAESTRO_ROOT-deprecated warning
            "MAESTRO_ROOT is deprecated; set OTAMAN_ROOT instead. "  # legacy: warning for deprecated MAESTRO_ROOT  # noqa: E501
            "Will be removed in otaman-core 1.0",
        )
        env_root = maestro_env
    else:
        env_root = otaman_env
    if env_root:
        p = Path(env_root).resolve()
        # bus-test-isolation 1.2: the env step accepts ONLY program roots
        # (platform.yaml present). An org-level path or a bare `.agents` dir
        # is rejected loudly — never silently accepted, never silently
        # skipped — so a poisoned OTAMAN_ROOT cannot create a rogue bus root.
        if (p / "platform.yaml").is_file():
            return p
        var = "OTAMAN_ROOT" if otaman_env else "MAESTRO_ROOT"
        raise RootResolutionError(
            f"{var}={p} is not a program root (no platform.yaml). Org-level "
            "paths and bare .agents directories are not accepted. Unset the "
            "variable or point it at a program directory."
        )

    # 3. Walk-up fallback (legacy layout: otaman artifacts in a parent directory)
    #
    # A LONE platform.yaml is not a program root. The walk used to stop at the
    # first one it saw, so from inside the self-contained copy `init` writes to
    # `launcher/` it returned `launcher/` itself — a config with no bus beside
    # it (cli-agent, 20261227T101752). The env step above has enforced
    # "program roots only" since bus-test-isolation 1.2; this is the same rule
    # applied to the step that actually walks.
    #
    # The bare-bus arm stays for the legacy layout this fallback exists for —
    # artifacts in a parent directory, possibly with no platform.yaml at all.
    # PREFER a program root, FALL BACK to the legacy match. Walking the whole
    # chain rather than stopping at the first hit is what lets both contracts
    # hold: `launcher/` loses to the meta one level up, while a legacy layout
    # with no program root anywhere still resolves exactly as it did.
    fallback: Path | None = None
    current = origin
    while current != current.parent:
        if is_program_root(current):
            return current
        if fallback is None and (
            (current / "platform.yaml").exists() or (current / ".agents").is_dir()
        ):
            fallback = current
        current = current.parent
    return fallback


def resolve_worktree_main(path: Path | None = None) -> Path | None:
    """If ``path`` is inside a git worktree, return the main repo's working tree.

    A linked worktree has a ``.git`` *file* (not directory) at its root. The
    file contains a single line ``gitdir: <path>`` pointing into the main
    repo's ``.git/worktrees/<name>/`` directory. From that gitdir we can
    recover the main repo's working tree as the great-grandparent.

    Walks up from ``path`` looking for any ``.git`` entry:

    - ``.git`` is a regular file → worktree marker, parse and resolve
    - ``.git`` is a directory     → ordinary repo (not a worktree)
    - ``.git`` not found          → not a git working tree at all

    Returns the absolute Path to the main repo's working tree, or ``None``
    when ``path`` is not inside a worktree (including when it's inside the
    main repo itself, or not in any repo). Defensive against malformed
    ``.git`` files: parse failures return ``None`` rather than raising.

    Used by :func:`find_maestro_root` so that hooks fired from inside a
    linked worktree can still locate the otaman folder via the main
    repo's ``.otaman`` / ``.maestro`` marker.  # legacy: .maestro fallback removed at 1.0
    """
    try:
        origin = (path or Path.cwd()).resolve()
    except (OSError, ValueError):
        return None

    current = origin
    while current != current.parent:
        git_entry = current / ".git"
        if git_entry.is_file():
            try:
                text = git_entry.read_text(encoding="utf-8")
            except OSError:
                return None
            for raw in text.splitlines():
                line = raw.strip()
                if not line.startswith("gitdir:"):
                    continue
                gitdir = line.split(":", 1)[1].strip()
                if not gitdir:
                    return None
                gitdir_path = Path(gitdir)
                if not gitdir_path.is_absolute():
                    try:
                        gitdir_path = (current / gitdir_path).resolve()
                    except (OSError, ValueError):
                        return None
                # gitdir = <main_repo>/.git/worktrees/<name>
                # main repo working tree = <main_repo>
                try:
                    if (
                        gitdir_path.parent.name == "worktrees"
                        and gitdir_path.parent.parent.name == ".git"
                    ):
                        return gitdir_path.parent.parent.parent.resolve()
                except (OSError, ValueError):
                    return None
                return None
            return None
        if git_entry.is_dir():
            # Ordinary (non-worktree) repo. Caller should keep using ``path``.
            return None
        current = current.parent
    return None


def worktree_equivalent(path: Path) -> tuple[Path, Path] | None:
    """``(same place in the main working tree, worktree top)`` for a path in a
    linked worktree, else ``None``.

    Stricter than :func:`resolve_worktree_main`: git's record in the main repo
    (``.git/worktrees/<name>/gitdir``) must point back at this worktree. A
    hand-written ``.git`` file in a subfolder would otherwise move that folder
    to the repo root, and with it to the repo owner's identity.
    """
    main = resolve_worktree_main(path)
    if main is None:
        return None
    origin = path.resolve()
    top = next((p for p in (origin, *origin.parents) if (p / ".git").is_file()), None)
    if top is None:
        return None
    try:
        text = (top / ".git").read_text(encoding="utf-8").strip()
        gitdir = (top / text.removeprefix("gitdir:").strip()).resolve()
        back = (gitdir / "gitdir").read_text(encoding="utf-8").strip()
        if (gitdir / back).resolve() != (top / ".git").resolve():
            return None
    except (OSError, ValueError):
        return None
    return main / origin.relative_to(top), top


def find_map_roots(folder: Path) -> list[Path]:
    """Folders that may hold the program map for *folder*, outermost first.

    For enforcement lookups: from markers and program roots on the way up, and
    never from ``OTAMAN_ROOT`` — the environment does not decide who may write
    (F013). Outermost first, so a marker planted deeper in a tree cannot
    replace the map the tree's root points at.
    """
    origin = folder.resolve()
    found: list[Path] = []
    for current in reversed((origin, *origin.parents)):
        marker = current / ".otaman"
        if not marker.is_file():
            marker = current / ".maestro"  # legacy: .maestro fallback removed at 1.0
        if marker.is_file():
            try:
                fields = parse_marker_fields(marker)
            except (OSError, ValueError):
                fields = {}
            rel = fields.get("otaman_root") or fields.get("maestro_root")  # legacy field
            if rel and _safe_marker_path(rel, marker):
                found.append((current / rel).resolve())
        if is_program_root(current):
            found.append(current)
    roots = [r for r in dict.fromkeys(found) if (r / "platform.yaml").is_file()]
    return [r for r in roots if _enforce_test_sentinel(r) is not None]


def parse_marker_fields(marker_path: Path) -> dict[str, str]:
    """Parse a ``.otaman`` marker file into a dict of fields.

    **File-shape only.** For directory-shape markers (``.otaman`` is a
    directory), use :func:`read_agent` which handles both shapes.

    Accepts two line formats, evaluated line-by-line:

    - **Legacy** — a single bare path line pointing to the otaman meta
      directory (e.g. ``../otaman-meta``). Stored as ``maestro_root``
      (legacy: field renamed to ``otaman_root`` at 1.0).
    - **Extended** — ``key: value`` lines for known fields, plus an
      optional bare path line.

    Known fields:

    - ``otaman_root`` — relative path to the otaman-meta directory.
      Written by ``otaman init``.
    - ``maestro_root`` — legacy alias for ``otaman_root`` (deprecated,
      removed at 1.0).
    - ``expected_account`` — legacy alias for ``expected_routing``
      (deprecated).
    - ``agent`` — **optional**; owner agent identity for this repo
      (e.g. ``core-agent``). Written by ``otaman init --update``.
      When present, :func:`read_agent` resolves to this value instead
      of falling through to the deprecated ``current-agent`` global
      file. Absent on repos not yet initialised with ``--update``.

    File-shape example::

        # .otaman
        otaman_root: ../otaman-meta
        agent: core-agent

    Directory-shape (not handled here — use :func:`read_agent`)::

        # .otaman/agent  (single-line text file)
        human

    Unknown ``key: value`` lines are ignored so that Windows absolute
    paths containing a colon (``C:/foo``) continue to parse as bare
    ``otaman_root`` / ``maestro_root`` values. Comment (``#``) and blank
    lines are skipped.
    """
    fields: dict[str, str] = {}
    try:
        text = marker_path.read_text(encoding="utf-8")
    except OSError:
        return fields
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            key, _, value = line.partition(":")
            key = key.strip()
            value = value.strip()
            if key in _KNOWN_MARKER_FIELDS:
                fields.setdefault(key, value)
                continue
        # Bare line → treat as maestro_root if not set (legacy: bare path mapping removed at 1.0)
        fields.setdefault(
            "maestro_root", line
        )  # legacy: bare path stored as maestro_root for compat
    return fields


def read_agent(start: Path | None = None) -> str | None:
    """Walk up from *start* and return the first agent identity found.

    Checks each ancestor directory for a ``.otaman`` marker in either shape:

    Shape (a) — regular file with an ``agent:`` field::

        # .otaman
        otaman_root: ../otaman-meta
        agent: core-agent

    Shape (b) — directory containing a single-line ``agent`` text file::

        # .otaman/agent
        human

    The walk skips entries that exist but carry no agent name (a file
    without ``agent:``, or a directory without an ``agent`` sub-file) and
    continues up to the next ancestor — identical to the behaviour in
    :func:`_find_maestro_root_from` for ``otaman_root``.

    For shape (b): if ``agent`` contains multiple lines only the first
    non-empty trimmed line is used; an empty or whitespace-only file is
    treated as absent.

    Returns:
        The agent name string, or ``None`` if the walk reaches the
        filesystem root without finding one.
    """
    current = (start or Path.cwd()).resolve()
    while current != current.parent:
        marker = current / ".otaman"
        if marker.is_file():
            agent = parse_marker_fields(marker).get("agent")
            if agent:
                return agent
        elif marker.is_dir():
            agent_file = marker / "agent"
            if agent_file.is_file():
                try:
                    lines = agent_file.read_text(encoding="utf-8").splitlines()
                    name = next((ln.strip() for ln in lines if ln.strip()), None)
                    if name:
                        return name
                except OSError:
                    pass
        current = current.parent
    return None


def find_marker(start: Path | None = None) -> Path | None:
    """Walk up from ``start`` (default: cwd) looking for an Otaman marker file.

    Prefers ``.otaman``; falls back to ``.maestro`` (legacy: removed at 1.0).
    Returns the marker path, or None if not found.
    """
    origin = (start or Path.cwd()).resolve()
    current = origin
    while current != current.parent:
        marker = current / ".otaman"
        if marker.is_file():
            return marker
        legacy = current / ".maestro"  # legacy: .maestro fallback removed at 1.0
        if legacy.is_file():
            return legacy
        current = current.parent
    return None


def read_expected_account(start: Path | None = None) -> str | None:
    """Return the ``expected_account`` field from the nearest Otaman marker.

    Checks ``.otaman`` (preferred) or ``.maestro`` (legacy: removed at 1.0).
    Returns None if no marker is found or the field is absent/empty.
    """
    marker = find_marker(start)
    if marker is None:
        return None
    value = parse_marker_fields(marker).get("expected_account")
    return value if value else None


def expand_config_dir(config_dir: str, shell: str, *, home: str | None = None) -> str:
    """Expand a ``config_dir`` spec for a target shell.

    The value comes from ``launch-settings.yaml accounts.<name>.config_dir``
    (e.g. ``~/.claude-personal``). Different shells expand tildes and env
    variables differently, and some shells (wsl, ssh) resolve on a different
    host entirely — in those cases we defer expansion to the target shell.

    Args:
        config_dir: Raw value from YAML. May contain ``~``, ``$HOME``,
            ``${HOME}``, ``$USERPROFILE``, ``${USERPROFILE}``.
        shell: Target shell name. Understood values:
            - ``powershell`` / ``pwsh`` / ``cmd`` — native Windows path output
            - ``bash`` / ``zsh`` / ``fish`` — POSIX-slash output, expanded
            - ``wsl`` / ``ssh`` — pass-through; target shell resolves
        home: Override for ``$HOME`` / ``~``. Defaults to ``Path.home()``.
            Mainly for tests and cross-shell expansion (e.g. a Windows
            launcher computing a WSL path without needing to shell out).

    Returns:
        A path string appropriate for the target shell. Empty input returns
        an empty string.
    """
    if not config_dir:
        return ""

    # Accept both forward and back slashes in the input.
    s = config_dir.replace("\\", "/")

    if shell in _DEFERRED_SHELLS:
        # Deferred: keep as-is (POSIX slashes already). Remote shell expands.
        return s

    # Local shell — expand env vars and tilde.
    resolved_home = home if home is not None else str(Path.home())
    resolved_home = resolved_home.replace("\\", "/")

    for token in ("${HOME}", "$HOME", "${USERPROFILE}", "$USERPROFILE"):
        s = s.replace(token, resolved_home)

    if s == "~":
        s = resolved_home
    elif s.startswith("~/"):
        s = f"{resolved_home}/{s[2:]}"

    if shell in _WINDOWS_SHELLS:
        return s.replace("/", "\\")
    return s.replace("\\", "/")


# --- Routing resolution (formerly "account", briefly "profile") -------------
# Routing name is the per-host identity scope used for Telegram routing,
# AFK state tagging, and bridge daemon endpoint files. Renamed from
# "account" 2026-05-09 (which was overloaded with provider-account
# vocabulary). Briefly renamed to "profile" but that collided with
# platform.yaml's existing profiles: block (repo-subset bundles), so
# settled on "routing". Legacy "account" name kept as fallback for one
# release window; sunset planned for otaman-core 1.0 alongside the
# .maestro marker dual-recognition.  # legacy: .maestro dual-recognition removed at 1.0

import os as _os  # noqa: E402 — deliberate late import, see comment above


def active_routing_env() -> str | None:
    """Read the active routing name from environment.

    Resolution order (most preferred first):
      1. ``OTAMAN_ACTIVE_ROUTING`` — current name (set by launcher).
      2. ``OTAMAN_ACTIVE_ACCOUNT`` — pre-rename otaman legacy.
      3. ``MAESTRO_ACTIVE_ACCOUNT`` — pre-rebrand legacy.
    """
    return (
        _os.environ.get("OTAMAN_ACTIVE_ROUTING")
        or _os.environ.get("OTAMAN_ACTIVE_ACCOUNT")
        or _os.environ.get(
            "MAESTRO_ACTIVE_ACCOUNT"
        )  # legacy: MAESTRO_ACTIVE_ACCOUNT removed at 1.0
    )


def read_expected_routing(start: Path | None = None) -> str | None:
    """Read expected routing name from Otaman marker.

    Reads both new field name (``expected_routing:``) and legacy field
    (``expected_account:``); prefers new when both are present.
    """
    marker = find_marker(start)
    if not marker:
        return None
    fields = parse_marker_fields(marker)
    return fields.get("expected_routing") or fields.get("expected_account")
