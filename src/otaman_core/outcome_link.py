"""A change's outcome id, and what the program's outcome register says about it.

outcome-id-key-and-enforcement 1.1/1.2. The id is ``outcome-id`` in
``.openspec.yaml``; ``outcome`` is free text, read as the id only when
``outcome-id`` is absent and the whole value is one. This is the only reading of
the link: stage 1 and the gates both take it from here.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from otaman_core.registry_access import read_register_fast

#: ``JTBD-57``, ``JTBD-118-interactive-spec-editing``, ``JTBD-99-102-slug``.
OUTCOME_ID_RE = re.compile(r"[A-Za-z]+-\d+(?:-[A-Za-z0-9-]+)?")


@dataclass(frozen=True)
class OutcomeRef:
    """The link as the change writes it. Nothing here was looked up."""

    outcome_id: str | None
    #: Set when both keys hold ids and they differ; names both.
    disagreement: str | None = None


def _as_id(value: Any) -> str | None:
    text = value.strip() if isinstance(value, str) else ""
    return text if OUTCOME_ID_RE.fullmatch(text) else None


def outcome_ref(change: Mapping[str, Any]) -> OutcomeRef:
    """The outcome id of a change's ``.openspec.yaml`` mapping.

    A filled ``outcome-id`` wins even when it is not shaped like an id: it is then
    an unknown id, not a reason to read the prose instead.
    """
    key = change.get("outcome-id")
    written = "" if key is None else str(key).strip()
    older = _as_id(change.get("outcome"))
    if not written:
        return OutcomeRef(older)
    if older is not None and older != written:
        return OutcomeRef(
            written,
            f"outcome-id {written!r} and outcome {older!r} differ; outcome-id is used",
        )
    return OutcomeRef(written)


# -- the register ---------------------------------------------------------------


def _platform(root: Path) -> Mapping[str, Any]:
    import yaml

    data = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8"))
    return data if isinstance(data, Mapping) else {}


def register_files(root: Path) -> list[Path] | None:
    """The program's outcome register files, ``None`` if it declares no register.

    *root* is the otaman folder. A register is declared by
    ``program.registries.strategy_repo``; the files are the declared one
    (``program.processes.outcomes.path``) and the ``outcomes*.yaml`` beside it,
    which hold delivered outcomes. ``OTAMAN_STRATEGY_DIR`` moves the folder.
    Raises when a register is declared and cannot be located.
    """
    platform = _platform(root)
    program = platform.get("program") or {}
    slug = (program.get("registries") or {}).get("strategy_repo")
    home = os.environ.get("OTAMAN_STRATEGY_DIR", "").strip()
    if not home:
        if not slug:
            return None
        paths = {
            str(r["name"]): str(r.get("path") or "")
            for r in platform.get("repos") or []
            if isinstance(r, Mapping) and r.get("name")
        }
        if not paths.get(str(slug)):
            raise ValueError(f"strategy_repo {slug!r} has no path in platform.yaml")
        home = str(root / paths[str(slug)])
    outcomes = (program.get("processes") or {}).get("outcomes") or {}
    register = Path(home).expanduser() / str(outcomes.get("path") or "outcomes.yaml")
    return sorted({register, *register.parent.glob("outcomes*.yaml")})


def read_outcomes(files: list[Path]) -> tuple[list[Mapping[str, Any]], list[str]]:
    """``(records, problems)``: a file that cannot be read is named, not skipped."""
    records: list[Mapping[str, Any]] = []
    problems: list[str] = []
    for path in files:
        try:
            entries = read_register_fast(path, missing_ok=False).data.get("outcomes") or []
            records.extend(r for r in entries if isinstance(r, Mapping))
        except Exception as exc:  # noqa: BLE001 - whatever fails, it was not checked
            problems.append(f"{path.name} cannot be read ({type(exc).__name__})")
    return records, problems


#: Delivered, which needs no chosen solution (``Done-Partial`` is the older name).
DELIVERED_STATUSES: tuple[str, ...] = ("Done", "Done-Partial")
#: Ready once a solution is chosen.
READY_STATUSES: tuple[str, ...] = ("Approved", "In-Progress")


def outcome_lacks(record: Mapping[str, Any]) -> str | None:
    """What an outcome still lacks to satisfy the link, ``None`` if nothing."""
    status = str(record.get("status") or "").strip()
    if status in DELIVERED_STATUSES:
        return None
    if status in READY_STATUSES:
        if str(record.get("chosen-solution") or "").strip():
            return None
        return f"is {status} without a chosen solution"
    return f"is {status or 'without a status'}, not Approved or In-Progress"


__all__ = [
    "DELIVERED_STATUSES",
    "OUTCOME_ID_RE",
    "READY_STATUSES",
    "OutcomeRef",
    "outcome_lacks",
    "outcome_ref",
    "read_outcomes",
    "register_files",
]
