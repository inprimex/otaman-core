"""Lifecycle-derived tracker closure (dispatch-idempotency-and-terminal-clear 1.1-1.3, 4.1).

The D5 floor gets its own class: the forbidden outcome is writing a human ack, and
"we do not do that" has to be a test, not a comment, because the cheap
implementation of arm 2 IS writing one.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from otaman_core.tracker_resolution import (
    CAUSE_NO_DECLARED_LINK,
    CAUSE_UNREADABLE_METADATA,
    HUMAN_ACK_SUFFIX,
    LIVE,
    RETIRING_VERDICTS,
    SATISFIED,
    SYSTEM_RESOLUTION_SUFFIX,
    TERMINAL,
    UNEVALUATED,
    UNEVALUATED_CAUSES,
    VERDICTS,
    TrackerResolution,
    TrackerResolutionError,
    find_archive_folder,
    find_change_citing,
    find_change_declaring,
    human_ack_path,
    is_human_acked,
    is_lifecycle_resolved,
    parse_system_resolution,
    render_system_resolution,
    resolve_tracker,
    resolve_tracker_by_stem,
    retired_by,
    system_resolution_path,
    write_system_resolution,
)


def _change(
    changes: Path,
    slug: str,
    *,
    stage: str | None = None,
    cites: str | None = None,
    answers: str | list[str] | None = None,
) -> Path:
    """A change folder. ``answers`` DECLARES the backlink; ``cites`` only motivates.

    Both are offered on purpose: ``cites`` writes free-text ``requested_by``, which
    task 1.4 forbids reading as a link, so fixtures using it are now the NEGATIVE
    case (the spec's "motivation text is not a link" scenario).
    """
    d = changes / slug
    d.mkdir(parents=True)
    lines = []
    if stage:
        lines.append(f"stage: {stage}")
    if cites:
        lines.append(f"requested_by: spec-agent (SCR {cites}, filed 2026-10-11)")
    if answers is not None:
        if isinstance(answers, str):
            lines.append(f"answers_trackers: {answers}")
        else:
            lines.append("answers_trackers:")
            lines.extend(f"  - {a}" for a in answers)
    if lines:
        (d / ".openspec.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return d


def _archived(
    changes: Path,
    date: str,
    slug: str,
    *,
    cites: str | None = None,
    answers: str | None = None,
) -> Path:
    d = changes / "archive" / f"{date}-{slug}"
    d.mkdir(parents=True)
    lines = []
    if cites or answers:
        lines.append("stage: archived")
    if cites:
        lines.append(f"requested_by: cli-agent survey {cites}")
    if answers:
        lines.append(f"answers_trackers: {answers}")
    if lines:
        (d / ".openspec.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return d


@pytest.fixture
def changes(tmp_path: Path) -> Path:
    d = tmp_path / "openspec" / "changes"
    d.mkdir(parents=True)
    return d


class TestPredicate:
    """Task 1.1 — terminal / satisfied / live, plus the evidence that decided it."""

    def test_archived_change_is_terminal_naming_its_archive_folder(self, changes: Path):
        _archived(changes, "2026-10-06", "llm-router-backend")
        r = resolve_tracker("llm-router-backend", changes)
        assert r.verdict == TERMINAL
        assert r.retires
        assert "2026-10-06-llm-router-backend" in r.evidence

    def test_existing_change_folder_is_satisfied_naming_the_folder(self, changes: Path):
        _change(changes, "spec-proposal-constitutional-gate", stage="spec-approved")
        r = resolve_tracker("spec-proposal-constitutional-gate", changes)
        assert r.verdict == SATISFIED
        assert r.retires
        assert "spec-proposal-constitutional-gate" in r.evidence
        assert "spec-approved" in r.evidence

    def test_neither_folder_is_live(self, changes: Path):
        r = resolve_tracker("never-existed", changes)
        assert r.verdict == LIVE
        assert not r.retires

    def test_stage_archived_in_place_is_terminal(self, changes: Path):
        """A change marked archived but not yet moved is terminal; the stage is truth."""
        _change(changes, "moved-later", stage="archived")
        r = resolve_tracker("moved-later", changes)
        assert r.verdict == TERMINAL
        assert "stage: archived" in r.evidence

    def test_archive_wins_over_a_stale_same_slug_change_folder(self, changes: Path):
        _change(changes, "both", stage="implemented")
        _archived(changes, "2026-11-01", "both")
        assert resolve_tracker("both", changes).verdict == TERMINAL

    def test_change_folder_without_openspec_is_satisfied(self, changes: Path):
        """An absent .openspec.yaml declares no gate; the folder's existence answers."""
        _change(changes, "no-metadata")
        r = resolve_tracker("no-metadata", changes)
        assert r.verdict == SATISFIED

    def test_every_verdict_carries_evidence(self, changes: Path):
        _change(changes, "a")
        _archived(changes, "2026-01-01", "b")
        for slug in ("a", "b", "c"):
            assert resolve_tracker(slug, changes).evidence


class TestArchiveMatching:
    def test_slug_match_is_exact_not_prefix(self, changes: Path):
        """status-heartbeat must not match status-heartbeat-v2 (measured slug pair)."""
        _archived(changes, "2026-09-23", "status-heartbeat-v2")
        assert find_archive_folder("status-heartbeat", changes) is None
        assert find_archive_folder("status-heartbeat-v2", changes) is not None

    def test_newest_date_wins_when_archived_twice(self, changes: Path):
        _archived(changes, "2026-05-30", "twice")
        _archived(changes, "2026-10-06", "twice")
        found = find_archive_folder("twice", changes)
        assert found is not None and found.name == "2026-10-06-twice"

    def test_undated_archive_dir_is_not_matched(self, changes: Path):
        (changes / "archive" / "no-date-prefix").mkdir(parents=True)
        assert find_archive_folder("no-date-prefix", changes) is None

    def test_missing_archive_dir_is_not_an_error(self, changes: Path):
        assert find_archive_folder("anything", changes) is None


class TestRefusesToGuess:
    """Task 1.3 — an unverifiable stage is not a terminal one (nss clause 2)."""

    def test_unparseable_openspec_stays_live_and_is_flagged(self, changes: Path):
        d = _change(changes, "broken")
        (d / ".openspec.yaml").write_text("stage: [unclosed\n", encoding="utf-8")
        r = resolve_tracker("broken", changes)
        assert r.verdict == LIVE
        assert r.unverifiable
        assert "does not parse" in r.evidence
        assert not r.retires

    def test_unverifiable_change_gets_no_resolution_written(self, changes: Path, tmp_path: Path):
        d = _change(changes, "broken")
        (d / ".openspec.yaml").write_text("stage: [unclosed\n", encoding="utf-8")
        r = resolve_tracker("broken", changes)
        with pytest.raises(TrackerResolutionError, match="could not be verified"):
            write_system_resolution(tmp_path / "acks", "20261011T102747-x", r)
        assert not (tmp_path / "acks").exists()

    def test_empty_openspec_is_not_unreadable(self, changes: Path):
        """An empty file parses to None — a change with no stage, not a refusal."""
        d = _change(changes, "empty")
        (d / ".openspec.yaml").write_text("", encoding="utf-8")
        r = resolve_tracker("empty", changes)
        assert r.verdict == SATISFIED
        assert not r.unverifiable

    def test_live_verdict_never_writes(self, changes: Path, tmp_path: Path):
        r = resolve_tracker("absent", changes)
        with pytest.raises(TrackerResolutionError, match="tracker is live"):
            write_system_resolution(tmp_path / "acks", "stem", r)

    def test_unknown_verdict_is_refused_at_construction(self):
        with pytest.raises(TrackerResolutionError, match="unknown verdict"):
            TrackerResolution(change="c", verdict="superseded", evidence="x")

    def test_verdict_without_evidence_is_refused(self):
        with pytest.raises(TrackerResolutionError, match="carries no evidence"):
            TrackerResolution(change="c", verdict=TERMINAL, evidence="")


class TestD5Floor:
    """The load-bearing ruling: auto-resolve SHALL NOT write a human ack."""

    def test_the_two_artifacts_are_different_files(self):
        assert SYSTEM_RESOLUTION_SUFFIX != HUMAN_ACK_SUFFIX
        acks = Path("/acks")
        assert system_resolution_path(acks, "s") != human_ack_path(acks, "s")

    def test_system_suffix_cannot_be_read_as_an_agent_ack(self):
        """Readers scan <stem>.<agent>.ack; '.system.ack' would look like an acker."""
        assert not SYSTEM_RESOLUTION_SUFFIX.endswith(".ack")

    def test_writing_a_resolution_creates_no_human_ack(self, changes: Path, tmp_path: Path):
        _archived(changes, "2026-10-06", "done")
        r = resolve_tracker("done", changes)
        acks = tmp_path / "acks"
        write_system_resolution(acks, "20261011T102747-stem", r)
        assert list(acks.glob(f"*{HUMAN_ACK_SUFFIX}")) == []
        assert len(list(acks.glob(f"*{SYSTEM_RESOLUTION_SUFFIX}"))) == 1

    def test_human_ack_count_is_unchanged_by_a_sweep(self, changes: Path, tmp_path: Path):
        """Gate 5.2's floor, unit-scale: a sweep mints no human decision record."""
        acks = tmp_path / "acks"
        acks.mkdir()
        human_ack_path(acks, "pre-existing").write_text("resolved\n", encoding="utf-8")
        before = sorted(p.name for p in acks.glob(f"*{HUMAN_ACK_SUFFIX}"))
        for i in range(5):
            _archived(changes, "2026-10-06", f"done-{i}")
            write_system_resolution(acks, f"stem-{i}", resolve_tracker(f"done-{i}", changes))
        assert sorted(p.name for p in acks.glob(f"*{HUMAN_ACK_SUFFIX}")) == before

    def test_a_stem_that_would_read_as_human_is_refused(self, tmp_path: Path):
        for stem in ("20261011T102747.human", f"20261011T102747{HUMAN_ACK_SUFFIX}"):
            with pytest.raises(TrackerResolutionError, match="read as a human decision"):
                system_resolution_path(tmp_path, stem)

    def test_only_terminal_and_satisfied_retire(self):
        assert LIVE not in RETIRING_VERDICTS
        assert UNEVALUATED not in RETIRING_VERDICTS, "an unjudged tracker must never retire"
        assert set(RETIRING_VERDICTS) == {TERMINAL, SATISFIED}
        assert set(VERDICTS) == {TERMINAL, SATISFIED, LIVE, UNEVALUATED}


class TestArtifactContent:
    def test_resolution_is_auditable_as_system_with_its_evidence(self, changes: Path, tmp_path):
        _archived(changes, "2026-09-23", "status-heartbeat")
        r = resolve_tracker("status-heartbeat", changes)
        at = datetime(2026, 12, 10, 11, 0, 0, tzinfo=UTC)
        fields = parse_system_resolution(render_system_resolution(r, at=at))
        assert fields["verdict"] == TERMINAL
        assert fields["change"] == "status-heartbeat"
        assert "2026-09-23-status-heartbeat" in fields["evidence"]
        assert fields["resolved-by"] == "system (lifecycle derivation)"
        assert fields["resolved-at"] == "2026-12-10T11:00:00Z"

    def test_round_trips_through_the_written_file(self, changes: Path, tmp_path: Path):
        _archived(changes, "2026-10-06", "done")
        r = resolve_tracker("done", changes)
        path = write_system_resolution(tmp_path / "acks", "stem", r)
        assert parse_system_resolution(path.read_text(encoding="utf-8"))["verdict"] == TERMINAL


class TestRetiredBy:
    """cli 3.1 — hide a row that is human-acked OR lifecycle-resolved, and say which."""

    def test_reports_neither_when_untouched(self, tmp_path: Path):
        assert retired_by(tmp_path, "stem") is None
        assert not is_human_acked(tmp_path, "stem")
        assert not is_lifecycle_resolved(tmp_path, "stem")

    def test_reports_system_when_only_derived(self, changes: Path, tmp_path: Path):
        _archived(changes, "2026-10-06", "done")
        acks = tmp_path / "acks"
        write_system_resolution(acks, "stem", resolve_tracker("done", changes))
        assert retired_by(acks, "stem") == "system"

    def test_reports_human_when_only_acked(self, tmp_path: Path):
        human_ack_path(tmp_path, "stem").write_text("approve\n", encoding="utf-8")
        assert retired_by(tmp_path, "stem") == "human"

    def test_human_wins_when_both_exist(self, changes: Path, tmp_path: Path):
        """A real decision outranks a derivation — never report a human call as a tidy-up."""
        _archived(changes, "2026-10-06", "done")
        acks = tmp_path / "acks"
        write_system_resolution(acks, "stem", resolve_tracker("done", changes))
        human_ack_path(acks, "stem").write_text("approve\n", encoding="utf-8")
        assert retired_by(acks, "stem") == "human"


class TestDeclaredLinkOnly:
    """Task 1.4 / design D8: the link is DECLARED, never inferred."""

    def test_finds_the_change_declaring_a_stem(self, changes: Path):
        _change(changes, "platform-schema-repo-ui-metadata", answers="20260708T211355")
        assert find_change_declaring("20260708T211355-core-agent-to-human", changes) == (
            "platform-schema-repo-ui-metadata",
            False,
        )

    def test_accepts_a_list_of_declared_stems(self, changes: Path):
        """A change may answer several trackers — 20261011T102812 exists as both types."""
        _change(changes, "two-trackers", answers=["20261011T102747", "20261011T102812"])
        for stem in ("20261011T102747-x", "20261011T102812-y"):
            assert find_change_declaring(stem, changes) == ("two-trackers", False)

    def test_finds_an_archived_change_and_strips_the_date(self, changes: Path):
        _archived(changes, "2026-10-06", "llm-router-backend", answers="20260622T210450")
        assert find_change_declaring("20260622T210450-x", changes) == ("llm-router-backend", True)

    def test_MOTIVATION_TEXT_IS_NOT_A_LINK(self, changes: Path):
        """The spec scenario, and the measured defect this field replaces.

        requested_by naming the SCR resolved 14 of 42 trackers on the live bus by
        COINCIDENCE — the SCR happened to be the cited motivator. Reading it is now
        forbidden (D8), so this fixture is the regression that proves we do not.
        """
        _change(changes, "motivated-only", stage="spec-approved", cites="20260708T211355")
        assert find_change_declaring("20260708T211355-x", changes) is None
        r = resolve_tracker_by_stem("20260708T211355-x", changes)
        assert r.verdict == UNEVALUATED
        assert r.cause == CAUSE_NO_DECLARED_LINK

    def test_a_stem_in_unrelated_prose_is_not_a_link(self, changes: Path):
        """Only the declared field counts, not a stem appearing anywhere in the file."""
        d = _change(changes, "prose", stage="spec-approved")
        (d / ".openspec.yaml").write_text(
            "stage: spec-approved\noutcome: resolves what 20260708T211355 asked about\n",
            encoding="utf-8",
        )
        assert find_change_declaring("20260708T211355-x", changes) is None

    def test_undeclared_stem_yields_none(self, changes: Path):
        _change(changes, "unrelated", answers="20260101T000000")
        assert find_change_declaring("20260920T212927-x", changes) is None

    def test_stem_without_a_timestamp_id_yields_none(self, changes: Path):
        assert find_change_declaring("not-a-stem", changes) is None

    def test_unparseable_candidate_is_skipped_not_fatal(self, changes: Path):
        d = _change(changes, "broken", stage="x")
        (d / ".openspec.yaml").write_text("x: [unclosed\n", encoding="utf-8")
        _change(changes, "good", answers="20260708T211355")
        assert find_change_declaring("20260708T211355-x", changes) == ("good", False)

    def test_the_retained_alias_has_the_new_behaviour(self, changes: Path):
        """plugin imports find_change_citing; it must inherit the prohibition."""
        _change(changes, "declared", answers="20260708T211355")
        _change(changes, "motivated", cites="20260101T000000")
        assert find_change_citing("20260708T211355-x", changes) == ("declared", False)
        assert find_change_citing("20260101T000000-x", changes) is None

    def test_resolves_end_to_end_by_stem(self, changes: Path):
        _archived(changes, "2026-09-17", "ratify-spec-approve-split", answers="20260913T214128")
        r = resolve_tracker_by_stem("20260913T214128-spec-agent-to-human", changes)
        assert r.verdict == TERMINAL
        assert r.cause is None


class TestUnevaluatedIsADistinctOutcome:
    """Task 1.5: a third outcome, not resolved and not still-pending."""

    def test_unlinkable_tracker_is_unevaluated_with_a_cause(self, changes: Path):
        r = resolve_tracker_by_stem("20260920T212927-spec-agent-to-human", changes)
        assert r.verdict == UNEVALUATED
        assert r.cause == CAUSE_NO_DECLARED_LINK
        assert not r.retires
        assert r.unverifiable
        assert "answers_trackers" in r.evidence
        assert "motivation text is not a link" in r.evidence

    def test_unevaluated_is_never_written(self, changes: Path, tmp_path: Path):
        r = resolve_tracker_by_stem("20260920T212927-x", changes)
        with pytest.raises(TrackerResolutionError):
            write_system_resolution(tmp_path / "acks", "20260920T212927-x", r)

    def test_the_cause_is_machine_readable_not_prose(self, changes: Path):
        """A surface groups by cause without regexing evidence (1.5's 'available')."""
        d = _change(changes, "broken", stage="x")
        (d / ".openspec.yaml").write_text(
            "answers_trackers: 20261011T102747\nstage: [unclosed\n", encoding="utf-8"
        )
        by_cause: dict[str, int] = {}
        for stem in ("20261011T102747-a", "20260101T000000-b", "20260102T000000-c"):
            r = resolve_tracker_by_stem(stem, changes)
            assert r.cause in UNEVALUATED_CAUSES
            by_cause[r.cause] = by_cause.get(r.cause, 0) + 1
        assert by_cause == {CAUSE_UNREADABLE_METADATA: 1, CAUSE_NO_DECLARED_LINK: 2}

    def test_an_unevaluated_verdict_without_a_cause_is_refused(self):
        with pytest.raises(TrackerResolutionError, match="needs a cause"):
            TrackerResolution(change="c", verdict=UNEVALUATED, evidence="x")

    def test_unevaluated_without_the_flag_is_refused(self):
        """The two consumers branch on different fields; they must not disagree.

        plugin's blocked guard reads `.unverifiable` (it predates this verdict), cli's
        doctor reads the verdict. An object where those disagree makes one silently
        wrong — plugin would report a tracker nothing could judge as known-pending.
        Found by cli-agent reading the dataclass after core #143.
        """
        with pytest.raises(TrackerResolutionError, match="must set unverifiable=True"):
            TrackerResolution(
                change="c",
                verdict=UNEVALUATED,
                evidence="x",
                cause=CAUSE_NO_DECLARED_LINK,
            )

    def test_live_with_the_flag_stays_legal(self):
        """resolve_tracker's unparseable branch: identified change, unreadable stage."""
        r = TrackerResolution(change="c", verdict=LIVE, evidence="x", unverifiable=True)
        assert r.unverifiable and r.verdict == LIVE

    def test_both_core_construction_sites_satisfy_the_invariant(self, changes: Path):
        """Not just constructible correctly — the real paths do it."""
        d = changes / "broken"
        d.mkdir(parents=True)
        (d / ".openspec.yaml").write_text(
            "answers_trackers:\n  - 20261011T102747\nstage: [unclosed\n", encoding="utf-8"
        )
        for stem in ("20261011T102747-a", "20260101T000000-b"):
            r = resolve_tracker_by_stem(stem, changes)
            assert r.verdict == UNEVALUATED
            assert r.unverifiable, f"{stem}: construction site dropped the flag"

    def test_a_cause_on_a_non_unevaluated_verdict_is_refused(self):
        with pytest.raises(TrackerResolutionError, match="only meaningful"):
            TrackerResolution(
                change="c", verdict=TERMINAL, evidence="x", cause=CAUSE_NO_DECLARED_LINK
            )

    def test_retiring_verdicts_carry_no_cause(self, changes: Path):
        _archived(changes, "2026-10-06", "done", answers="20260622T210450")
        assert resolve_tracker_by_stem("20260622T210450-x", changes).cause is None


class TestEvidenceIsHonestAboutWhyItRefused:
    """A refusal must send the operator to the right fix (plugin-agent, 2.4 review).

    The verdict was already safe in both cases — LIVE, unverifiable, never written.
    The EVIDENCE was false for one of them, and evidence is the part this module
    makes non-negotiable: "no change declares this tracker" tells an operator to add
    a backlink when the real fix is to repair a YAML file.
    """

    def test_unparseable_citing_change_is_named_not_reported_as_absent(
        self, changes: Path, tmp_path: Path
    ):
        d = changes / "broken-change"
        d.mkdir(parents=True)
        (d / ".openspec.yaml").write_text(
            "stage: [unclosed\nanswers_trackers: 20261011T102747\n",
            encoding="utf-8",
        )
        r = resolve_tracker_by_stem("20261011T102747-spec-agent-to-human", changes)
        assert r.verdict == UNEVALUATED
        assert r.cause == CAUSE_UNREADABLE_METADATA
        assert r.unverifiable
        assert "broken-change" in r.evidence
        assert "does not parse" in r.evidence
        assert "no change declares this tracker" not in r.evidence
        with pytest.raises(TrackerResolutionError):
            write_system_resolution(tmp_path / "acks", "20261011T102747-x", r)

    def test_genuinely_absent_still_says_so(self, changes: Path):
        r = resolve_tracker_by_stem("20260101T000000-nobody-declares-me", changes)
        assert "no change declares this tracker" in r.evidence
        assert r.cause == CAUSE_NO_DECLARED_LINK

    def test_a_parseable_declaration_is_unaffected(self, changes: Path):
        _change(changes, "fine", stage="spec-approved", answers="20261011T102747")
        r = resolve_tracker_by_stem("20261011T102747-x", changes)
        assert r.verdict == SATISFIED

    def test_live_is_structurally_unreachable_from_the_by_stem_path(self, changes: Path):
        """A linked tracker retires; an unlinked one is UNEVALUATED. Neither is LIVE.

        Guards the docstring claim. If someone makes LIVE reachable here, a count a
        surface reports stops being a tautology, and this test says so.
        """
        _change(changes, "in-flight", stage="spec-approved", answers="20260622T210351")
        assert resolve_tracker_by_stem("20260622T210351-x", changes).verdict == SATISFIED
        for stem in ("20260101T000000-absent", "20260102T000000-also-absent"):
            r = resolve_tracker_by_stem(stem, changes)
            assert r.verdict == UNEVALUATED and r.unverifiable


class TestTheBrokenFileScanHandlesEveryYamlShape:
    """The gap plugin-agent found before this shipped (20261210T143406).

    The first version required the field name and the stem on the SAME line, so the
    idiomatic multi-line list fell through to "no change declares this tracker" —
    the false evidence core #141 removed, reachable again for the shape every real
    .openspec.yaml uses. Only the inline form worked.
    """

    STEM = "20261011T102747"

    def _cause(self, changes: Path, body: str) -> str | None:
        d = changes / "broken-change"
        d.mkdir(parents=True)
        (d / ".openspec.yaml").write_text(body, encoding="utf-8")
        return resolve_tracker_by_stem(f"{self.STEM}-x", changes).cause

    @pytest.mark.parametrize(
        "shape",
        [
            "answers_trackers:\n  - {stem}\n",
            "answers_trackers: [{stem}]\n",
            "answers_trackers: {stem}\n",
            "answers_trackers:\n  - 20260101T000000\n  - {stem}\n",
            "answers_trackers:\n\n  - {stem}\n",
            "answers_trackers:\n- {stem}\n",
        ],
        ids=[
            "multiline",
            "inline",
            "scalar",
            "multiline-second",
            "blank-in-block",
            "unindented-dash",
        ],
    )
    def test_every_declaration_shape_reaches_the_unreadable_cause(self, changes: Path, shape: str):
        body = shape.format(stem=self.STEM) + "stage: [unclosed\n"
        assert self._cause(changes, body) == CAUSE_UNREADABLE_METADATA

    def test_a_stem_in_prose_elsewhere_is_still_not_a_declaration(self, changes: Path):
        """The scan must not degenerate into 'the stem appears somewhere in the file'."""
        body = (
            "answers_trackers:\n  - 20260101T000000\n"
            "stage: [unclosed\n"
            f"outcome: resolves what {self.STEM} asked about\n"
        )
        assert self._cause(changes, body) == CAUSE_NO_DECLARED_LINK

    def test_a_broken_file_without_the_field_is_not_a_declaration(self, changes: Path):
        body = f"requested_by: cli-agent survey {self.STEM}\nstage: [unclosed\n"
        assert self._cause(changes, body) == CAUSE_NO_DECLARED_LINK

    def test_the_block_ends_at_the_next_top_level_key(self, changes: Path):
        """A stem under a LATER key is not inside this field's block."""
        body = (
            "answers_trackers:\n  - 20260101T000000\n"
            f"origin: relayed from {self.STEM}\n"
            "stage: [unclosed\n"
        )
        assert self._cause(changes, body) == CAUSE_NO_DECLARED_LINK
