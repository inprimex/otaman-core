"""Which proposal a spec-change-request belongs to.

spec-proposal-constitutional-gate 1.10. A request may name the one it revises with
``revises: <stem>``. The request so named, and any it names in turn, are one
proposal with the new one, known by the FIRST request's stem. The stem is the file
name of the message without ``.md``, looked up on the live bus and in its archive.

A wrong reference is refused, never read as a new proposal.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from otaman_core.frontmatter import is_cc_copy, parse

REQUEST_TYPE = "spec-change-request"
REVISES_FIELD = "revises"

#: A message stem: a file name, never a path.
STEM_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,198}[A-Za-z0-9_-])?")


class RevisionError(ValueError):
    """The chain cannot be followed. :attr:`value` is the reference that is wrong."""

    def __init__(self, value: object, why: str) -> None:
        super().__init__(f"{value!r} {why}")
        self.value = value


def _bus(root: Path) -> Path:
    import yaml

    rel = ".agents/bus"
    try:
        config = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8"))
        rel = str(config["communication"]["bus_path"])
    except Exception:  # noqa: BLE001 - not declared: a wrong guess only refuses
        pass
    return root / rel


def _find(bus: Path, stem: str) -> Path | None:
    """``active``, ``archive`` or an archive month folder; the name must match exactly."""
    name = f"{stem}.md"
    try:
        folders = [bus / "active", bus / "archive"]
        if folders[1].is_dir():
            folders += sorted((p for p in folders[1].iterdir() if p.is_dir()), reverse=True)
        for folder in folders:
            # listdir, not exists(): a case-blind file system would accept another
            # spelling, and the spelling is what sessions are counted under
            if folder.is_dir() and name in os.listdir(folder):
                return folder / name
    except OSError as exc:
        raise RevisionError(stem, f"cannot be looked up on the bus: {exc}") from exc
    return None


def request_chain(root: Path, stem: str, *, proposer: str | None = None) -> list[str]:
    """*stem* and every request it revises, newest first; the last is the first stem.

    Every request in the chain must be from *proposer*, or, when none is given, from
    the sender of *stem*. Raises :class:`RevisionError`.
    """
    return [name for name, _ in _follow(root, stem, proposer, same_proposer=True)]


def revision_chain(root: Path, stem: str) -> list[tuple[str, dict[str, Any]]]:
    """``(stem, front matter)`` of *stem* and every request it revises, newest first.

    Unlike :func:`request_chain` the senders may differ: ``human`` may revise an
    agent's request. For reading what a chain carries, not for counting sessions.
    """
    return _follow(root, stem, None, same_proposer=False)


def _follow(
    root: Path, stem: str, proposer: str | None, *, same_proposer: bool
) -> list[tuple[str, dict[str, Any]]]:
    bus = _bus(Path(root))
    chain: list[tuple[str, dict[str, Any]]] = []
    value: object = stem
    while True:
        if not (isinstance(value, str) and STEM_RE.fullmatch(value)):
            raise RevisionError(value, "is not a message stem")
        if any(value == name for name, _ in chain):
            raise RevisionError(value, "leads back to itself")
        path = _find(bus, value)
        if path is None:
            raise RevisionError(value, "names no message")
        try:
            front, _ = parse(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError) as exc:
            raise RevisionError(value, f"cannot be read: {exc}") from exc
        if front.get("type") != REQUEST_TYPE:
            raise RevisionError(value, f"is not a {REQUEST_TYPE}")
        if is_cc_copy(front):
            raise RevisionError(value, "is a CC copy, not the request itself")
        sender = str(front.get("from") or "").strip()
        proposer = proposer or sender
        if same_proposer and (not sender or sender != proposer):
            raise RevisionError(
                value, f"is a request of {sender or 'nobody'}, not of {proposer or 'anybody'}"
            )
        chain.append((value, front))
        if REVISES_FIELD not in front:
            return chain
        value = front[REVISES_FIELD]


def first_request_stem(root: Path, stem: str, *, proposer: str | None = None) -> str:
    """The stem the proposal of *stem* is known by.

    *root* is the otaman folder. Before filing a request that revises another, call
    ``first_request_stem(root, revises, proposer=<the filer>)``: it raises
    :class:`RevisionError` for a reference that would start nothing.
    """
    return request_chain(root, stem, proposer=proposer)[-1]


__all__ = [
    "REQUEST_TYPE",
    "REVISES_FIELD",
    "STEM_RE",
    "RevisionError",
    "first_request_stem",
    "request_chain",
    "revision_chain",
]
