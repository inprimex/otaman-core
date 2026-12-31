"""Change trail — every merged change to shipped code names the reason it was made.

``merged-change-trail``: a commit message carries ``Change: <spec change name>``
or ``Small-fix: <reason>``. The line lives in a commit message rather than the
pull-request text because a squash merge keeps the messages and loses the text
(design D1), and because it needs no git host.

Sibling of :mod:`otaman_core.changelog_fragment` and built the same way: the
evaluator is pure (the caller gives commit messages and paths), and
:func:`main` is the one CI line that does the git reading::

    python -m otaman_core.change_trail --check --base origin/main --mode warn

What needs a line is exactly what needs a changelog fragment
(:func:`~otaman_core.changelog_fragment.is_shipped_path`), except a change that
touches only dependency manifests and lock files (design D2).
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Any

from otaman_core.changelog_fragment import (
    fragment_paths,
    is_shipped_path,
    resolve_fragment_config,
)
from otaman_core.policy import GIT_STANDARD_RULES, PolicyError

CHANGE_PREFIX = "Change:"
SMALL_FIX_PREFIX = "Small-fix:"

MODES: tuple[str, ...] = ("off", "warn", "block")
DEFAULT_MODE = "warn"

# ---------------------------------------------------------------------------
# contract and schema patterns
#
# THE home of the patterns the write guard protects (design D3). The plugin's
# ``check-ownership.sh`` keeps its own copy because it must work without Python;
# a test there pins the two lists to each other.

#: File-name patterns that mark a contract file wherever it lives.
CONTRACT_FILE_PATTERNS: tuple[str, ...] = (
    "*.openapi.yaml",
    "*.openapi.yml",
    "*.swagger.yaml",
    "*.swagger.yml",
    "*.proto",
)
#: Directory names whose whole content is a contract or schema.
CONTRACT_DIR_NAMES: tuple[str, ...] = ("contracts", "schemas")
#: Directory names whose whole content is a spec file.
SPEC_DIR_NAMES: tuple[str, ...] = ("openspec",)

#: Dependency manifests and lock files, by file name (design D2: decided by the
#: files, never by the name of a bot, which anyone can take).
DEPENDENCY_FILE_PATTERNS: tuple[str, ...] = (
    "pyproject.toml",
    "uv.lock",
    "poetry.lock",
    "Pipfile",
    "Pipfile.lock",
    "requirements*.txt",
    "constraints*.txt",
    "package.json",
    "package-lock.json",
    "npm-shrinkwrap.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "bun.lock",
    "bun.lockb",
    "Cargo.toml",
    "Cargo.lock",
    "go.mod",
    "go.sum",
    "Gemfile",
    "Gemfile.lock",
    "composer.json",
    "composer.lock",
)

#: Fragment kinds that close the short lane.
_NOT_SMALL_CATEGORIES = ("feature", "removal")

_CHANGE_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")

_PROPOSE_HINT = "propose it with `otaman propose` and add a `Change: <spec change name>` line"

_LINE_FORMS = (
    f"  {CHANGE_PREFIX} <spec change name>\n"
    f"  {SMALL_FIX_PREFIX} <reason>\n"
    "Put one of them at the start of a line in a commit message."
)


def _posix(path: str) -> str:
    norm = str(path).replace("\\", "/").strip()
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def is_contract_path(path: str) -> bool:
    """Whether *path* is a contract or schema file, as the write guard sees it."""
    parts = _posix(path).split("/")
    if any(part in CONTRACT_DIR_NAMES for part in parts[:-1]):
        return True
    return any(fnmatchcase(parts[-1], pattern) for pattern in CONTRACT_FILE_PATTERNS)


def is_spec_path(path: str) -> bool:
    """Whether *path* is a file under ``openspec/``."""
    return any(part in SPEC_DIR_NAMES for part in _posix(path).split("/")[:-1])


def is_dependency_file(path: str) -> bool:
    """Whether *path* is a dependency manifest or lock file."""
    name = posixpath.basename(_posix(path))
    return any(fnmatchcase(name, pattern) for pattern in DEPENDENCY_FILE_PATTERNS)


def is_change_name(name: str) -> bool:
    """Whether *name* has the shape of a spec change name (design D5).

    Shape only. Whether the change exists is checked by the sweep, which runs
    where the specs are.
    """
    return _CHANGE_NAME.fullmatch(name) is not None


@dataclass(frozen=True)
class TrailLines:
    """The trail lines found in a set of commit messages."""

    changes: list[str] = field(default_factory=list)
    small_fixes: list[str] = field(default_factory=list)
    #: ``Change:`` values that do not have the shape of a change name.
    malformed_changes: list[str] = field(default_factory=list)


def parse_trail(messages: Iterable[str]) -> TrailLines:
    """Read every line that STARTS with ``Change:`` or ``Small-fix:``.

    Any line of any message, not only git's trailer block: a squash joins
    several messages and only the last block would count (design D1). A line
    with no value is not a reason and is ignored. Repeats are reported once.
    """
    changes: dict[str, None] = {}
    fixes: dict[str, None] = {}
    malformed: dict[str, None] = {}
    for message in messages:
        for line in str(message).splitlines():
            if line.startswith(CHANGE_PREFIX):
                value = line[len(CHANGE_PREFIX) :].strip()
                if value:
                    (changes if is_change_name(value) else malformed)[value] = None
            elif line.startswith(SMALL_FIX_PREFIX):
                value = line[len(SMALL_FIX_PREFIX) :].strip()
                if value:
                    fixes[value] = None
    return TrailLines(list(changes), list(fixes), list(malformed))


def resolve_change_trail_mode(rules: Mapping[str, Any] | None) -> str:
    """The effective ``change_trail.mode`` from a policy's rules.

    Unset means ``warn``. A bare ``off`` in YAML loads as ``False``, so that is
    read as ``off``. Any other value raises :class:`PolicyError` — a typo must
    not quietly turn a ``block`` into a warning.
    """
    block = (rules or {}).get("change_trail")
    if block is None:
        return DEFAULT_MODE
    if not isinstance(block, Mapping):
        raise PolicyError(f"change_trail must be a mapping, got {type(block).__name__}")
    mode = block.get("mode")
    if mode is None:
        return DEFAULT_MODE
    if mode is False:
        return "off"
    if mode not in MODES:
        raise PolicyError(f"change_trail.mode must be one of {', '.join(MODES)}; got {mode!r}")
    return str(mode)


@dataclass(frozen=True)
class TrailVerdict:
    """The verdict on one change, independent of the mode it is enforced in."""

    ok: bool
    #: Whether this change needs a line at all.
    required: bool
    reason: str
    changes: list[str] = field(default_factory=list)
    small_fixes: list[str] = field(default_factory=list)
    malformed_changes: list[str] = field(default_factory=list)
    shipped: list[str] = field(default_factory=list)
    #: Files and fragments that close the short lane, when it was asked for.
    not_small: list[str] = field(default_factory=list)


def evaluate(
    commit_messages: Iterable[str],
    changed_paths: Iterable[str],
    *,
    added_paths: Iterable[str],
    rules: Mapping[str, Any] | None = None,
) -> TrailVerdict:
    """Decide whether a change carries the reason it was made. Pure: no I/O.

    ``changed_paths`` is every path the change touches (deletions included);
    ``added_paths`` the ones it creates, which is what "adds a ``feature``
    fragment" is decided on. ``rules`` defaults to the shipped git standard.

    A ``Change:`` line covers the whole change. Without one, a ``Small-fix:``
    line is refused when the change touches a contract, schema or ``openspec/``
    file, or adds a ``feature`` or ``removal`` fragment — even when no shipped
    code changed.
    """
    cfg = resolve_fragment_config(dict(rules if rules is not None else GIT_STANDARD_RULES))
    paths = [_posix(p) for p in changed_paths if _posix(p)]
    lines = parse_trail(commit_messages)
    shipped = [p for p in paths if is_shipped_path(p, cfg)]
    dependency_only = bool(shipped) and all(is_dependency_file(p) for p in shipped)
    required = bool(shipped) and not dependency_only

    def verdict(ok: bool, reason: str, not_small: list[str] | None = None) -> TrailVerdict:
        return TrailVerdict(
            ok=ok,
            required=required,
            reason=reason,
            changes=lines.changes,
            small_fixes=lines.small_fixes,
            malformed_changes=lines.malformed_changes,
            shipped=shipped,
            not_small=not_small or [],
        )

    if lines.changes:
        return verdict(True, f"covered by spec change {', '.join(lines.changes)}")

    malformed = ""
    if lines.malformed_changes:
        malformed = "; not a change name: " + ", ".join(repr(v) for v in lines.malformed_changes)

    if lines.small_fixes:
        added = [_posix(p) for p in added_paths if _posix(p)]
        heavy = [p for p in paths if is_contract_path(p) or is_spec_path(p)]
        heavy += [
            p
            for p in fragment_paths(added, cfg)
            if p.split(".")[-2].lower() in _NOT_SMALL_CATEGORIES
        ]
        if heavy:
            return verdict(
                False,
                f"not a small fix: {', '.join(heavy)} — {_PROPOSE_HINT}{malformed}",
                heavy,
            )
        return verdict(True, f"small fix: {'; '.join(lines.small_fixes)}{malformed}")

    if dependency_only:
        return verdict(True, "only dependency manifests and lock files changed")
    if not shipped:
        return verdict(True, "no shipped-code changes")
    return verdict(
        False,
        f"{len(shipped)} shipped-code file(s) changed with no "
        f"`{CHANGE_PREFIX}` or `{SMALL_FIX_PREFIX}` line{malformed}",
    )


# ---------------------------------------------------------------------------
# the core-invokable gate (task 1.2)

#: Exit codes, the same as ``changelog_fragment``: refused / could not check.
_REFUSED = 3
_CANNOT_CHECK = 2


@dataclass(frozen=True)
class ChangeSet:
    """What git says about ``base..HEAD``."""

    commit_messages: list[str] = field(default_factory=list)
    changed_paths: list[str] = field(default_factory=list)
    added_paths: list[str] = field(default_factory=list)


def read_change(base: str, cwd: str | None = None) -> tuple[ChangeSet, str | None]:
    """``(change, error)`` — commit messages of ``base..HEAD`` and the merge-base diff.

    The one git reader for this gate, so a wrapper reaches the same verdict. On
    error the change is empty and must not be evaluated: "could not read" is not
    "nothing changed".
    """
    import subprocess

    def git(*args: str) -> tuple[str, str | None]:
        try:
            result = subprocess.run(
                ["git", *args],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
                cwd=cwd,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return "", f"git {args[0]} failed: {exc}"
        if result.returncode != 0:
            detail = (result.stderr or "").strip().splitlines()
            why = detail[0] if detail else "unknown error"
            return "", f"git {args[0]} against {base!r} failed: {why}"
        return result.stdout, None

    log, err = git("log", "-z", "--format=%B", f"{base}..HEAD", "--")
    if err:
        return ChangeSet(), err
    # --no-renames: a renamed schema must show under its old name as well.
    diff, err = git("diff", "--name-status", "--no-renames", "-z", f"{base}...HEAD", "--")
    if err:
        return ChangeSet(), err

    fields = diff.split("\0")
    changed: list[str] = []
    added: list[str] = []
    for status, path in zip(fields[0::2], fields[1::2], strict=False):
        changed.append(path)
        if status == "A":
            added.append(path)
    messages = [m for m in log.split("\0") if m.strip()]
    return ChangeSet(messages, changed, added), None


def main(argv: list[str] | None = None) -> int:
    """``python -m otaman_core.change_trail --check --base <ref> --mode off|warn|block``.

    ``off`` does nothing, ``warn`` prints the finding and succeeds, ``block``
    exits 3. A git failure exits 2 in ``warn`` and ``block``: a check that could
    not run must not look like a pass.
    """
    import argparse
    import sys

    parser = argparse.ArgumentParser(
        prog="python -m otaman_core.change_trail",
        description="Check that a change to shipped code names the reason it was made.",
    )
    parser.add_argument("--check", action="store_true", help="run the gate (required)")
    parser.add_argument(
        "--base", default="origin/main", help="base ref to compare with (default: origin/main)"
    )
    parser.add_argument(
        "--mode",
        choices=MODES,
        default=resolve_change_trail_mode(GIT_STANDARD_RULES),
        help="strictness (default: %(default)s)",
    )
    args = parser.parse_args(argv)

    if not args.check:
        parser.error("nothing to do — pass --check")
    if args.mode == "off":
        print("change trail: off")
        return 0

    change, err = read_change(args.base)
    if err:
        print(f"ERROR: change trail not checked: {err}", file=sys.stderr)
        return _CANNOT_CHECK

    verdict = evaluate(change.commit_messages, change.changed_paths, added_paths=change.added_paths)
    if verdict.ok:
        print(f"change trail: OK — {verdict.reason}")
        return 0

    blocking = args.mode == "block"
    out = sys.stderr if blocking else sys.stdout
    head = "Refused" if blocking else "change trail: WARNING (not blocking)"
    print(f"{head} — {verdict.reason}.", file=out)
    if not verdict.not_small:
        print(_LINE_FORMS, file=out)
    return _REFUSED if blocking else 0


__all__ = [
    "CHANGE_PREFIX",
    "CONTRACT_DIR_NAMES",
    "CONTRACT_FILE_PATTERNS",
    "DEFAULT_MODE",
    "DEPENDENCY_FILE_PATTERNS",
    "MODES",
    "SMALL_FIX_PREFIX",
    "SPEC_DIR_NAMES",
    "ChangeSet",
    "TrailLines",
    "TrailVerdict",
    "evaluate",
    "is_change_name",
    "is_contract_path",
    "is_dependency_file",
    "is_spec_path",
    "parse_trail",
    "read_change",
    "resolve_change_trail_mode",
]


if __name__ == "__main__":
    raise SystemExit(main())
