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
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from otaman_core.spec_lifecycle import openspec_is_unreadable, read_openspec, read_stage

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

#: UNEVALUATED when the tracker's change cannot be IDENTIFIED at all (task 1.5).
#: A third outcome, distinct from resolved and from still-pending: "we did not
#: manage to judge this" is not the same claim as "we judged it and it is open",
#: and a surface that renders them alike cannot be triaged — which is the defect
#: this whole arm exists to remove, one level up. Never retires; see :attr:`cause`.
UNEVALUATED = "unevaluated"

#: The verdict vocabulary (task 1.1, extended by 1.5). Consumers assert against
#: THIS tuple, never an inline copy — seam 4.1 fails on each consuming side if it
#: is shadowed or inlined.
VERDICTS: tuple[str, ...] = (TERMINAL, SATISFIED, LIVE, UNEVALUATED)

#: Why a tracker came back :data:`UNEVALUATED`, as a machine-readable token rather
#: than prose. Task 1.5 requires the cause be "available to callers"; a surface that
#: has to regex the evidence sentence to group causes is one refactor from silence.
CAUSE_NO_DECLARED_LINK = "no-declared-link"
CAUSE_UNREADABLE_METADATA = "unreadable-metadata"

#: Every cause an UNEVALUATED verdict can carry. A consumer rendering the count by
#: cause (the spec's "state the count and the cause") iterates this.
UNEVALUATED_CAUSES: tuple[str, ...] = (CAUSE_NO_DECLARED_LINK, CAUSE_UNREADABLE_METADATA)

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
    #: For an UNEVALUATED verdict, WHY — one of :data:`UNEVALUATED_CAUSES`. None for
    #: every other verdict. Kept machine-readable so a surface can group by cause
    #: without parsing :attr:`evidence` prose (task 1.5).
    cause: str | None = None

    def __post_init__(self) -> None:
        if self.verdict not in VERDICTS:
            raise TrackerResolutionError(
                f"unknown verdict {self.verdict!r}; known verdicts are {list(VERDICTS)}"
            )
        if not self.evidence:
            raise TrackerResolutionError(
                f"verdict {self.verdict!r} for {self.change!r} carries no evidence"
            )
        # An UNEVALUATED verdict without a cause is the silence this change removes:
        # "we could not judge it" is only actionable if it says why.
        if self.verdict == UNEVALUATED and self.cause not in UNEVALUATED_CAUSES:
            raise TrackerResolutionError(
                f"{self.change!r}: an {UNEVALUATED} verdict needs a cause from "
                f"{list(UNEVALUATED_CAUSES)}; got {self.cause!r}"
            )
        # UNEVALUATED implies unverifiable. Enforced because two consumers branch on
        # DIFFERENT fields for the same question: plugin's blocked guard reads
        # ``.unverifiable`` (it predates this verdict), cli's doctor reads the
        # verdict. An object where they disagree makes one of them silently wrong —
        # plugin would report a tracker nothing could judge as known-pending, which
        # is the overclaim their 2.4 exists to remove. Found by cli-agent reading
        # this dataclass after core #143 (20261210T155916); both construction sites
        # in core already pass the flag, so this closes a hole rather than changing
        # behaviour. LIVE + unverifiable stays legal: that is resolve_tracker's
        # unparseable branch, reached with a change already identified.
        if self.verdict == UNEVALUATED and not self.unverifiable:
            raise TrackerResolutionError(
                f"{self.change!r}: an {UNEVALUATED} verdict must set unverifiable=True — "
                "a consumer branching on the flag and one branching on the verdict "
                "would otherwise disagree about the same resolution"
            )
        if self.verdict != UNEVALUATED and self.cause is not None:
            raise TrackerResolutionError(
                f"{self.change!r}: cause {self.cause!r} is only meaningful for an "
                f"{UNEVALUATED} verdict, not {self.verdict!r}"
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

#: The DECLARED tracker backlink (task 1.4, design D8). A change's
#: ``.openspec.yaml`` records here, and ONLY here, the tracker stem(s) it answers.
#: A string or a list of strings.
#:
#: This field's only meaning is that link, which is the whole point: the derivation
#: reads nothing else. ``requested_by`` keeps its free-text motivation role and is
#: NEVER read as a link — measured, only 14 of 42 pending trackers could be linked
#: through it, and those resolved because the SCR happened to BE the cited
#: motivator rather than because a link existed (20261210T105903).
TRACKER_BACKLINK_FIELD = "answers_trackers"

#: Free-text fields that must NOT be read as a link, named so the prohibition is
#: greppable rather than merely absent. Reading any of these would re-create the
#: coincidence this field replaces, and D8 rejects it explicitly: a derivation that
#: depends on prose breaks the first time an author writes prose, invisibly.
NOT_A_LINK_FIELDS: tuple[str, ...] = ("requested_by", "origin", "outcome")


def declared_trackers(change: Mapping[str, Any]) -> tuple[str, ...]:
    """The tracker stems a change DECLARES it answers (task 1.4).

    Reads :data:`TRACKER_BACKLINK_FIELD` from a parsed ``.openspec.yaml`` mapping and
    normalises the string-or-list form to a tuple. Exposed rather than left private
    because the alternative is each consumer re-implementing that normalisation —
    three copies of one parse, which is the drift shape design D3 forbids. Empty
    tuple when the field is absent, empty, or not a string/list of strings.

    Does NOT validate that the stems exist. A declared link to a tracker nobody filed
    is a different defect from a missing declaration, and conflating them would make
    the second invisible.
    """
    declared = change.get(TRACKER_BACKLINK_FIELD)
    values = [declared] if isinstance(declared, str) else declared
    if not isinstance(values, list):
        return ()
    return tuple(v.strip() for v in values if isinstance(v, str) and v.strip())


def find_change_declaring(stem: str, changes_dir: Path) -> tuple[str, bool] | None:
    """The change DECLARING *stem* in :data:`TRACKER_BACKLINK_FIELD`, or None.

    Task 1.4 / design D8. Reads that field and nothing else: not ``requested_by``,
    not any other free text, and never a similarity match between a tracker's
    subject and a change's name (D9 forbids the latter outright, because a wrong
    retirement is undetectable by construction — nobody goes looking for a row that
    is gone).

    Single-homed here because a tracker names no change and a change declares one
    in exactly one place, so every consumer otherwise re-derives the reverse index
    and they drift (design D3).

    **This replaced a free-text scan, and the replacement LOSES links.** The old
    implementation read ``requested_by`` and resolved 14 of 42 pending trackers on
    this program's bus — by coincidence, where the SCR happened to be the cited
    motivator. Those 14 now come back :data:`UNEVALUATED` until the backlink is
    declared or backfilled, which is the honest state: the link was never recorded.
    D8 rules the backfill explicitly NOT a ship blocker.
    """
    stem_id_match = _STEM_ID.search(stem)
    if stem_id_match is None:
        return None
    stem_id = stem_id_match.group(1)

    for folder, archived in _candidate_folders(changes_dir):
        openspec = folder / ".openspec.yaml"
        if not openspec.is_file() or openspec_is_unreadable(openspec):
            continue
        declared = read_openspec(openspec).get(TRACKER_BACKLINK_FIELD)
        if not _declares(declared, stem_id):
            continue
        name = folder.name
        if archived:
            m = _ARCHIVE_DIR.match(name)
            name = m.group("slug") if m else name
        return name, archived
    return None


def _declares(declared: Any, stem_id: str) -> bool:
    """Whether a declared backlink value names *stem_id*.

    Accepts a bare string or a list of them. A declared value is matched on its OWN
    stem id, so a full stem and its id both work and a caller cannot accidentally
    match on surrounding prose — the field is not prose, and this keeps it that way
    even if someone writes a sentence into it.
    """
    values = [declared] if isinstance(declared, str) else declared
    if not isinstance(values, list):
        return False
    for value in values:
        if not isinstance(value, str):
            continue
        m = _STEM_ID.search(value)
        if m is not None and m.group(1) == stem_id:
            return True
    return False


#: Retained name for the declared-link lookup. plugin imports this; the behaviour
#: changed under it (declared field only, never free text) rather than the name,
#: so a consumer keeps working and inherits the prohibition for free.
find_change_citing = find_change_declaring


def _declares_in_broken_text(text: str, stem_id: str) -> bool:
    """Whether *text* declares *stem_id* under the backlink field, without parsing.

    The file does not parse, so there is no structured value to read — but the
    declaration still has a SHAPE, and honouring only part of it was a real gap.
    Reported by plugin-agent before this landed (20261210T143406): the first version
    required the field name and the stem on the SAME line, so the idiomatic form

        answers_trackers:
          - 20261011T102747

    did not match, and the refusal fell back to "no change declares this tracker" —
    exactly the false evidence core #141 existed to remove, reachable only by the
    inline ``[...]`` form almost nobody writes by hand.

    So: find the field, then read its BLOCK — the field's own line plus the indented
    or list-shaped lines that follow, stopping at the next thing that looks like a
    top-level key. A stem in unrelated prose elsewhere in the file still does not
    count, which keeps this from degenerating into "the stem appears somewhere".

    Erring toward detection is deliberate: the verdict is UNEVALUATED either way, so
    a false positive costs only a more specific refusal message, while a false
    negative costs the misleading cause this function exists to prevent.
    """
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if TRACKER_BACKLINK_FIELD not in line:
            continue
        if stem_id in line:
            return True
        for following in lines[i + 1 :]:
            if not following.strip():
                continue
            # A new top-level key ends the block; indented or list-shaped lines
            # continue it.
            if not following[:1].isspace() and not following.lstrip().startswith("-"):
                break
            if stem_id in following:
                return True
    return False


def _unparseable_declaring(stem_id: str, changes_dir: Path) -> str | None:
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
        if _declares_in_broken_text(text, stem_id):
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
    """Resolve a tracker from its own stem, via :func:`find_change_declaring`.

    The convenience both consumers want, with the unlinkable case handled ONCE and
    conservatively (tasks 1.4 and 1.5). A tracker whose change cannot be IDENTIFIED
    returns :data:`UNEVALUATED` with a :attr:`TrackerResolution.cause`, never
    :data:`LIVE` — "we did not manage to judge this" is a different claim from "we
    judged it and it is still open", and :func:`write_system_resolution` refuses
    both. A queue row that cannot be traced to a change stays in the queue, and a
    surface can now say how many and why.

    **A LIVE verdict from THIS entry point remains structurally unreachable.**
    A tracker that links to an existing change folder is :data:`SATISFIED` by design
    — D3 defines satisfied as "the change folder exists, the approval happened
    however it came to be recorded" — so a tracker for an IN-FLIGHT change retires
    too. Noted because it is easy to misread a count as a finding (I did, and said
    so to spec-agent): "zero trackers are genuinely live" is a tautology of this
    path, not a measurement of the corpus. The informative numbers are how many
    RETIRE versus how many are UNEVALUATED, and 1.5 exists to make the second one
    sayable. Found by plugin-agent reading this path for 2.4.
    """
    found = find_change_declaring(stem, changes_dir)
    if found is not None:
        return resolve_tracker(found[0], changes_dir)

    # Distinguish "nothing declares this" from "something does and will not parse".
    # Both refuse to resolve; they send an operator to different fixes, and 1.5
    # requires the cause be available rather than inferred from the prose.
    stem_id_match = _STEM_ID.search(stem)
    if stem_id_match is not None:
        broken = _unparseable_declaring(stem_id_match.group(1), changes_dir)
        if broken is not None:
            return TrackerResolution(
                change=broken,
                verdict=UNEVALUATED,
                cause=CAUSE_UNREADABLE_METADATA,
                evidence=(
                    f"change {broken!r} names this tracker but its .openspec.yaml "
                    "does not parse — cannot verify its stage; refusing to resolve "
                    "(fail closed)"
                ),
                unverifiable=True,
            )

    return TrackerResolution(
        change=stem,
        verdict=UNEVALUATED,
        cause=CAUSE_NO_DECLARED_LINK,
        evidence=(
            f"no change declares this tracker in {TRACKER_BACKLINK_FIELD!r} — the "
            "link is not recorded anywhere, and motivation text is not a link; "
            "refusing to resolve (fail closed)"
        ),
        unverifiable=True,
    )
