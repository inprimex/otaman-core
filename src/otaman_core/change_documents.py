"""What a requirement critic reads of a change, and who may read it.

critique-depth-by-mistake-level 1.1. The documents are ``proposal.md``,
``design.md``, ``tasks.md`` and the spec deltas. The class of a change is the
``sensitivity`` of its ``.openspec.yaml`` and of the request it was made from.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from otaman_core.proposal_chain import RevisionError, revision_chain
from otaman_core.sensitivity import SENSITIVITY_FIELD, SensitivityError, proposal_sensitivity

_TICK_RE = re.compile(r"^(\s*[-*] )\[[xX]\]", re.MULTILINE)


def requirement_documents(change_dir: Path) -> dict[str, str]:
    """``{path inside the change: text}``, whole, in a fixed order.

    Empty when there is nothing to read. Raises :class:`OSError` or
    :class:`UnicodeError` for a document that is there and cannot be read: a
    critic must not be given a part as the whole.
    """
    change_dir = Path(change_dir)
    names = ["proposal.md", "design.md", "tasks.md"]
    names += sorted(p.relative_to(change_dir).as_posix() for p in change_dir.glob("specs/**/*.md"))
    return {
        name: (change_dir / name).read_text(encoding="utf-8")
        for name in names
        if (change_dir / name).is_file()
    }


def documents_digest(documents: Mapping[str, str]) -> str:
    """Which text was read. Line endings and ticked tasks do not change it."""
    digest = hashlib.sha256()
    for name in sorted(documents):
        text = documents[name].replace("\r\n", "\n")
        if name == "tasks.md":
            text = _TICK_RE.sub(r"\1[ ]", text)
        digest.update(f"{name}\0{len(text)}\0{text}".encode())
    return digest.hexdigest()


def request_stems(openspec: Mapping[str, Any]) -> tuple[str, ...]:
    """The requests a change says it was made from.

    ``scr_proposal_stem``, and the ``answers_trackers`` entries that are
    spec-change-requests by name.
    """
    named: list[Any] = [openspec.get("scr_proposal_stem")]
    trackers = openspec.get("answers_trackers")
    if isinstance(trackers, list):
        named += [t for t in trackers if "spec-change-request" in str(t)]
    return tuple(dict.fromkeys(str(s).strip() for s in named if s))


def change_sensitivity(root: Path, openspec: Mapping[str, Any]) -> str | None:
    """The class of a change, ``None`` if unrestricted.

    The change file cannot lower the class of its request. Raises
    :class:`SensitivityError` when the class cannot be told: then no one may be
    asked to read the change.
    """
    classes: set[str] = set()
    if SENSITIVITY_FIELD in openspec:
        value = openspec[SENSITIVITY_FIELD]
        if not (isinstance(value, str) and value.strip()):
            raise SensitivityError(f"the change carries an unreadable sensitivity: {value!r}")
        classes.add(value.strip())
    for stem in request_stems(openspec):
        try:
            revision_chain(root, stem)
            requested = proposal_sensitivity(root, stem)
        except RevisionError as exc:
            raise SensitivityError(
                f"the change names a request whose class cannot be read: {exc}"
            ) from exc
        if requested is not None:
            classes.add(requested)
    if len(classes) > 1:
        raise SensitivityError(
            f"the change and its request carry different classes: {', '.join(sorted(classes))}"
        )
    return classes.pop() if classes else None


__all__ = [
    "change_sensitivity",
    "documents_digest",
    "request_stems",
    "requirement_documents",
]
