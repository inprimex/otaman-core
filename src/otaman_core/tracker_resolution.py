"""Lifecycle-derived closure for bus trackers.

dispatch-idempotency-and-terminal-clear tasks 1.1-1.3, and the core half of seam 4.1.

Nothing retires a tracking message when its change reaches a terminal stage, so
the human's approval queue accretes: measured 2026-12-09 on this bus, 138
``spec-change-request`` files with 21 presented as pending, of which 11 mapped to
an archive folder and 7 to a live change folder. **86% of the queue was dead and
the three real items were indistinguishable from the eighteen others.**

This module is the ONE derivation both tracker types read — ``spec-approval-pending``
and ``spec-change-request`` are siblings sharing a stem (``20261011T102812`` exists
as both), so two implementations would be two answers about one change (design D3).
It sits beside :mod:`otaman_core.spec_lifecycle` rather than inside it: that module
owns the stage machine and its gates, this one owns tracker closure derived FROM it,
and it reads the stage through ``spec_lifecycle`` instead of re-parsing
``.openspec.yaml`` itself.

**The load-bearing ruling (D5): this never writes a human ack.** The console's
pending filter is ``<stem>.human.ack`` alone, so the cheap implementation is to
write one of those — and that is forbidden. A ``human.ack`` asserts that the HUMAN
decided; an approve/reject is gated on real human confirmation with deliberately no
bypass. A system that forges that marker to tidy a queue destroys the one record
saying a human decided, and on 2026-12-09 it would have minted 18 false approvals.
Closure-by-derivation and decision-by-human are therefore different facts in
different files: :data:`SYSTEM_RESOLUTION_SUFFIX` vs :data:`HUMAN_ACK_SUFFIX`, and
:func:`write_system_resolution` refuses to write the latter under any argument.

**And it refuses to guess (1.3).** A change whose ``.openspec.yaml`` is present but
unparseable has a stage that cannot be READ, and an unverifiable stage is not a
terminal one (no-silent-success clause 2). Such a tracker stays :data:`LIVE`, flagged
:attr:`TrackerResolution.unverifiable`, and no resolution is emitted for it — the
same fail-closed shape ``check_dispatch_gate_at`` owns for the dispatch gate, which
exists because a swallowed parse error once dispatched five assignments for a change
still at ``stage: authored`` (sghc, 2026-09-30).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from otaman_core.spec_lifecycle import openspec_is_unreadable, read_stage

#: A tracker is TERMINAL when its change is archived — the work is done and filed
#: away, so the tracker can never become actionable again.
TERMINAL = "terminal"

#: SATISFIED when its change folder exists — the approval happened, however it came
#: to be recorded. The tracker asked for a change that now exists; it is answered.
SATISFIED = "satisfied"

#: LIVE when neither holds: the tracker is still asking something. Also the verdict
#: for a change whose stage cannot be read (1.3) — refusing to resolve is the
#: conservative direction, because a wrongly-retired tracker is invisible.
LIVE = "live"

#: The verdict vocabulary (task 1.1). Consumers assert against THIS tuple, never an
#: inline copy — seam 4.1 fails on each consuming side if it is shadowed or inlined.
VERDICTS: tuple[str, ...] = (TERMINAL, SATISFIED, LIVE)

#: The verdicts that retire a tracker from a human-facing queue. ``LIVE`` is absent
#: by construction: it is the verdict that means "leave this row alone".
RETIRING_VERDICTS: tuple[str, ...] = (TERMINAL, SATISFIED)

#: The system-resolution artifact, written next to the bus acks. DISTINCT from
#: :data:`HUMAN_ACK_SUFFIX` and never the same file (D5). Chosen not to end in
#: ``.ack`` so it cannot be mistaken for an agent ack by a reader scanning
#: ``<stem>.<agent>.ack``, which would make "system" look like an agent that acked.
SYSTEM_RESOLUTION_SUFFIX = ".system.resolved"

#: The human decision marker, named here ONLY so the distinction is greppable and
#: assertable from core. This module never writes it; :func:`write_system_resolution`
#: refuses outright. cli owns writing it, gated on real human confirmation.
HUMAN_ACK_SUFFIX = ".human.ack"

#: ``<date>-<slug>`` archive folder naming, e.g. ``2026-10-06-llm-router-backend``.
_ARCHIVE_DIR = re.compile(r"^(?P<date>\d{4}-\d{2}-\d{2})-(?P<slug>.+)$")


class TrackerResolutionError(ValueError):
    """A system resolution that must not be written."""


@dataclass(frozen=True)
class TrackerResolution:
    """What the lifecycle says about one tracker, and what said it.

    ``evidence`` is never empty: a verdict without the thing that decided it is an
    assertion a reader has to take on trust, and this whole change exists because a
    queue full of untraceable rows cannot be triaged.
    """

    change: str
    verdict: str
    evidence: str
    unverifiable: bool = False

    def __post_init__(self) -> None:
        if self.verdict not in VERDICTS:
            raise TrackerResolutionError(
                f"unknown verdict {self.verdict!r}; known verdicts are {list(VERDICTS)}"
            )
        if not self.evidence:
            raise TrackerResolutionError(
                f"verdict {self.verdict!r} for {self.change!r} carries no evidence"
            )

    @property
    def retires(self) -> bool:
        """Whether this verdict retires the tracker from a human-facing queue."""
        return self.verdict in RETIRING_VERDICTS


def find_archive_folder(change: str, changes_dir: Path) -> Path | None:
    """The ``archive/<date>-<change>`` folder for *change*, or None.

    Matches the slug after the date prefix EXACTLY, so ``status-heartbeat`` does not
    match ``status-heartbeat-v2``. Newest date wins if a slug was archived twice.
    """
    archive = changes_dir / "archive"
    if not archive.is_dir():
        return None
    matches = []
    for entry in archive.iterdir():
        if not entry.is_dir():
            continue
        m = _ARCHIVE_DIR.match(entry.name)
        if m and m.group("slug") == change:
            matches.append((m.group("date"), entry))
    if not matches:
        return None
    return max(matches)[1]


def resolve_tracker(change: str, changes_dir: Path) -> TrackerResolution:
    """Is this tracker still live? (task 1.1 — the single derivation, design D3.)

    *changes_dir* is the ``openspec/changes`` directory; *change* is the change slug
    a tracker refers to. Returns the verdict plus the evidence that decided it.

    Order matters. An ARCHIVED change is terminal even if a stale folder of the same
    slug also exists under ``changes/``, because archival is the later and stronger
    fact. A change folder present with a readable ``stage: archived`` is terminal too
    — the stage is authoritative where the folder has not been moved yet.
    """
    archived = find_archive_folder(change, changes_dir)
    if archived is not None:
        return TrackerResolution(
            change=change, verdict=TERMINAL, evidence=f"archive folder {archived.name}"
        )

    folder = changes_dir / change
    if not folder.is_dir():
        return TrackerResolution(
            change=change,
            verdict=LIVE,
            evidence=f"no change folder {change!r} and no archive folder",
        )

    openspec = folder / ".openspec.yaml"
    if openspec_is_unreadable(openspec):
        # 1.3 / nss clause 2: the stage is DECLARED and could not be read. Refusing
        # to resolve keeps the tracker visible; claiming terminal here would retire a
        # row on the strength of a file we failed to parse.
        return TrackerResolution(
            change=change,
            verdict=LIVE,
            evidence=(
                f"cannot verify stage — {openspec.name} is present but does not parse; "
                "refusing to resolve (fail closed)"
            ),
            unverifiable=True,
        )

    stage = read_stage(openspec)
    if stage == "archived":
        return TrackerResolution(
            change=change, verdict=TERMINAL, evidence=f"stage: archived in {openspec.name}"
        )

    return TrackerResolution(
        change=change,
        verdict=SATISFIED,
        evidence=f"change folder {change}" + (f" at stage: {stage}" if stage else ""),
    )


def system_resolution_path(acks_dir: Path, stem: str) -> Path:
    """Where the system resolution for *stem* lives.

    Refuses any stem that would make the path collide with a human ack (D5). A stem
    is attacker-irrelevant here but caller-fallible: ``<stem>.human`` would otherwise
    land on ``<stem>.human.system.resolved``, which reads as a human artifact.
    """
    if stem.endswith(HUMAN_ACK_SUFFIX) or stem.endswith(".human"):
        raise TrackerResolutionError(
            f"refusing to derive a system-resolution path from stem {stem!r}: it would "
            f"read as a human decision record ({HUMAN_ACK_SUFFIX})"
        )
    return acks_dir / f"{stem}{SYSTEM_RESOLUTION_SUFFIX}"


def human_ack_path(acks_dir: Path, stem: str) -> Path:
    """Where the HUMAN decision marker for *stem* lives — for READING only.

    Provided so consumers stop hardcoding the suffix (cli has it at four sites) and
    so "is this row retired, and by which of the two" is answerable from one place
    (cli 3.1). Nothing in core writes this file.
    """
    return acks_dir / f"{stem}{HUMAN_ACK_SUFFIX}"


def render_system_resolution(resolution: TrackerResolution, *, at: datetime | None = None) -> str:
    """The artifact's content: auditable as auto-resolved, with its evidence.

    Key/value lines rather than a bare verb (which is all a ``human.ack`` carries),
    because a reader must be able to say WHY a row disappeared without re-deriving it.
    """
    when = (at or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return (
        f"verdict: {resolution.verdict}\n"
        f"change: {resolution.change}\n"
        f"evidence: {resolution.evidence}\n"
        f"resolved-by: system (lifecycle derivation)\n"
        f"resolved-at: {when}\n"
    )


def parse_system_resolution(text: str) -> dict[str, str]:
    """Parse a rendered resolution back into its fields (cli 3.1 reads this)."""
    fields: dict[str, str] = {}
    for line in text.splitlines():
        key, _, value = line.partition(":")
        if _ and key.strip():
            fields[key.strip()] = value.strip()
    return fields


def write_system_resolution(
    acks_dir: Path,
    stem: str,
    resolution: TrackerResolution,
    *,
    at: datetime | None = None,
) -> Path:
    """Write the system resolution for *stem*; refuse when the verdict does not retire.

    Refusals, both loud (1.3 / D5):

    - a ``LIVE`` verdict emits nothing — including the unverifiable case, which is
      the whole point of 1.3: a change whose stage cannot be read never gets a
      resolution written on its behalf;
    - the path can never be a ``human.ack`` (:func:`system_resolution_path`).
    """
    if not resolution.retires:
        detail = "stage could not be verified" if resolution.unverifiable else "tracker is live"
        raise TrackerResolutionError(
            f"refusing to write a system resolution for {resolution.change!r}: {detail} "
            f"({resolution.evidence})"
        )
    path = system_resolution_path(acks_dir, stem)
    acks_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(render_system_resolution(resolution, at=at), encoding="utf-8")
    return path


def is_lifecycle_resolved(acks_dir: Path, stem: str) -> bool:
    """Whether *stem* was retired by derivation (not by a human)."""
    return system_resolution_path(acks_dir, stem).is_file()


def is_human_acked(acks_dir: Path, stem: str) -> bool:
    """Whether *stem* was decided by a human."""
    return human_ack_path(acks_dir, stem).is_file()


def retired_by(acks_dir: Path, stem: str) -> str | None:
    """Which of the two retired *stem*: ``'human'``, ``'system'``, or None (cli 3.1).

    The human record wins when both exist: a real decision outranks a derivation,
    and the console must never report a human's call as a system tidy-up.
    """
    if is_human_acked(acks_dir, stem):
        return "human"
    if is_lifecycle_resolved(acks_dir, stem):
        return "system"
    return None


#: Matches a bus message stem's timestamp id, e.g. ``20261011T102747`` (and the
#: longer ``...T10274701`` dispatch form).
_STEM_ID = re.compile(r"\b(20\d{6}T\d{6}\d*)\b")

#: Fields in a change's ``.openspec.yaml`` that may cite the tracker that prompted
#: it. ``requested_by`` is FREE TEXT naming whatever motivated the change — a
#: survey, an incident relay, or an SCR — so it is a usable hint and NOT a backlink.
#: See :func:`find_change_citing` for the measured consequence.
CITATION_FIELDS: tuple[str, ...] = ("requested_by", "scr", "tracker", "origin")


def find_change_citing(stem: str, changes_dir: Path) -> tuple[str, bool] | None:
    """The change whose ``.openspec.yaml`` cites *stem*: ``(slug, archived)`` or None.

    Single-homed here because a tracker names no change and a change declares no
    tracker, so EVERY consumer otherwise builds this reverse index itself — which is
    the duplicated-derivation shape design D3 forbids (plugin 2.4 and cli 3.1 would
    be two answers about one tracker).

    **Measured coverage on this program's live corpus, 2026-12-10 — read this before
    relying on it.** Of 42 unacked trackers (19 ``spec-change-request`` +
    23 ``spec-approval-pending``), only 14 are resolvable this way: 6 SCRs and 8
    approval-pendings. The other 28 are cited by no change at all.

    The reason is not missing data, it is the wrong field. ``requested_by`` records
    what MOTIVATED a change, not which tracker is waiting on it:
    ``archive/2026-10-01-shared-logic-single-home`` is archived with its tracker
    ``20260920T212927`` still unacked, and its ``requested_by`` cites the two agent
    surveys (``20260920T211415``, ``20260920T211539``) that prompted the work. The
    tracker stem appears nowhere. Where this function does resolve a tracker, it is
    because the SCR happened to BE the cited motivator — a coincidence, not a link.

    So a None here means "no declared link", never "this tracker is live". Callers
    MUST leave such a tracker visible rather than treat an unresolvable one as
    closable — retiring a row on a guess is the failure this change exists to
    prevent, one direction over.
    """
    stem_id_match = _STEM_ID.search(stem)
    if stem_id_match is None:
        return None
    stem_id = stem_id_match.group(1)

    for folder, archived in _candidate_folders(changes_dir):
        openspec = folder / ".openspec.yaml"
        if not openspec.is_file() or openspec_is_unreadable(openspec):
            continue
        try:
            text = openspec.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if stem_id in set(_STEM_ID.findall(text)):
            name = folder.name
            if archived:
                m = _ARCHIVE_DIR.match(name)
                name = m.group("slug") if m else name
            return name, archived
    return None


def _unparseable_citing(stem_id: str, changes_dir: Path) -> str | None:
    """A change whose ``.openspec.yaml`` MENTIONS *stem_id* but does not parse.

    :func:`find_change_citing` skips unreadable metadata, which is right for it —
    an unparseable file cannot be trusted to establish a link. But the caller then
    cannot tell "nothing declares this tracker" from "something declares it and its
    metadata is broken", and those have opposite fixes: add a backlink, versus
    repair the YAML. Reported by plugin-agent reading the by-stem path for
    dispatch-idempotency 2.4; the verdict was already safe, the EVIDENCE was false.

    Matched textually on purpose: the file does not parse, so there is no structured
    field to read, and the stem's presence in the raw text is the strongest honest
    signal available.
    """
    for folder, archived in _candidate_folders(changes_dir):
        openspec = folder / ".openspec.yaml"
        if not openspec.is_file() or not openspec_is_unreadable(openspec):
            continue
        try:
            text = openspec.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if stem_id in set(_STEM_ID.findall(text)):
            name = folder.name
            if archived:
                m = _ARCHIVE_DIR.match(name)
                name = m.group("slug") if m else name
            return name
    return None


def _candidate_folders(changes_dir: Path) -> list[tuple[Path, bool]]:
    """Change folders then archive folders, each flagged ``archived``."""
    if not changes_dir.is_dir():
        return []
    folders = [
        (d, False) for d in sorted(changes_dir.iterdir()) if d.is_dir() and d.name != "archive"
    ]
    archive = changes_dir / "archive"
    if archive.is_dir():
        folders += [(d, True) for d in sorted(archive.iterdir()) if d.is_dir()]
    return folders


def resolve_tracker_by_stem(stem: str, changes_dir: Path) -> TrackerResolution:
    """Resolve a tracker from its own stem, via :func:`find_change_citing`.

    The convenience both consumers want, with the unlinkable case handled ONCE and
    conservatively: no declared link means :data:`LIVE`, flagged
    :attr:`TrackerResolution.unverifiable`, and :func:`write_system_resolution` will
    refuse it. A queue row that cannot be traced to a change stays in the queue.

    **A LIVE verdict from THIS entry point is always unverifiable, structurally.**
    Noted because it is easy to misread a count as a finding (I did, and said so to
    spec-agent). A tracker that links to an existing change folder is
    :data:`SATISFIED` by design — D3 defines satisfied as "the change folder exists,
    the approval happened however it came to be recorded" — so a tracker for an
    IN-FLIGHT change retires too. Reaching LIVE-and-verifiable here would need the
    cited folder to vanish between the lookup and the resolve. Therefore "zero
    trackers are genuinely live" is a tautology of this path, not a measurement of
    the corpus; the informative numbers are how many RETIRE versus how many are
    unverifiable. Found by plugin-agent reading this path for 2.4.
    """
    found = find_change_citing(stem, changes_dir)
    if found is not None:
        return resolve_tracker(found[0], changes_dir)

    # Distinguish "nothing declares this" from "something does and will not parse".
    # Both refuse to resolve, but they send an operator to different fixes.
    stem_id_match = _STEM_ID.search(stem)
    if stem_id_match is not None:
        broken = _unparseable_citing(stem_id_match.group(1), changes_dir)
        if broken is not None:
            return TrackerResolution(
                change=broken,
                verdict=LIVE,
                evidence=(
                    f"change {broken!r} mentions this tracker but its .openspec.yaml "
                    "does not parse — cannot verify its stage; refusing to resolve "
                    "(fail closed)"
                ),
                unverifiable=True,
            )

    return TrackerResolution(
        change=stem,
        verdict=LIVE,
        evidence=(
            "no change declares this tracker — cannot verify which change it "
            "refers to; refusing to resolve (fail closed)"
        ),
        unverifiable=True,
    )
