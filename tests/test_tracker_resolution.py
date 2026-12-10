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
    HUMAN_ACK_SUFFIX,
    LIVE,
    RETIRING_VERDICTS,
    SATISFIED,
    SYSTEM_RESOLUTION_SUFFIX,
    TERMINAL,
    VERDICTS,
    TrackerResolution,
    TrackerResolutionError,
    find_archive_folder,
    find_change_citing,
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
    changes: Path, slug: str, *, stage: str | None = None, cites: str | None = None
) -> Path:
    d = changes / slug
    d.mkdir(parents=True)
    lines = []
    if stage:
        lines.append(f"stage: {stage}")
    if cites:
        lines.append(f"requested_by: spec-agent (SCR {cites}, filed 2026-10-11)")
    if lines:
        (d / ".openspec.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return d


def _archived(changes: Path, date: str, slug: str, *, cites: str | None = None) -> Path:
    d = changes / "archive" / f"{date}-{slug}"
    d.mkdir(parents=True)
    if cites:
        (d / ".openspec.yaml").write_text(
            f"stage: archived\nrequested_by: cli-agent survey {cites}\n", encoding="utf-8"
        )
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

    def test_live_is_not_a_retiring_verdict(self):
        assert LIVE not in RETIRING_VERDICTS
        assert set(RETIRING_VERDICTS) == {TERMINAL, SATISFIED}
        assert set(VERDICTS) == {TERMINAL, SATISFIED, LIVE}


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


class TestReverseLookup:
    def test_finds_the_change_citing_a_stem(self, changes: Path):
        _change(changes, "platform-schema-repo-ui-metadata", cites="20260708T211355")
        assert find_change_citing("20260708T211355-core-agent-to-human", changes) == (
            "platform-schema-repo-ui-metadata",
            False,
        )

    def test_finds_an_archived_change_and_strips_the_date(self, changes: Path):
        _archived(changes, "2026-10-06", "llm-router-backend", cites="20260622T210450")
        assert find_change_citing("20260622T210450-x", changes) == ("llm-router-backend", True)

    def test_uncited_stem_yields_none(self, changes: Path):
        _change(changes, "unrelated", cites="20260101T000000")
        assert find_change_citing("20260920T212927-x", changes) is None

    def test_unlinkable_tracker_stays_live_and_unverifiable(self, changes: Path):
        """The measured 28-of-42 case: no change declares the tracker."""
        r = resolve_tracker_by_stem("20260920T212927-spec-agent-to-human", changes)
        assert r.verdict == LIVE
        assert r.unverifiable
        assert "no change declares this tracker" in r.evidence

    def test_unlinkable_tracker_is_never_written(self, changes: Path, tmp_path: Path):
        r = resolve_tracker_by_stem("20260920T212927-x", changes)
        with pytest.raises(TrackerResolutionError):
            write_system_resolution(tmp_path / "acks", "20260920T212927-x", r)

    def test_resolves_end_to_end_by_stem(self, changes: Path):
        _archived(changes, "2026-09-17", "ratify-spec-approve-split", cites="20260913T214128")
        r = resolve_tracker_by_stem("20260913T214128-spec-agent-to-human", changes)
        assert r.verdict == TERMINAL

    def test_stem_without_a_timestamp_id_yields_none(self, changes: Path):
        assert find_change_citing("not-a-stem", changes) is None

    def test_unparseable_candidate_is_skipped_not_fatal(self, changes: Path):
        d = _change(changes, "broken")
        (d / ".openspec.yaml").write_text("x: [unclosed\n", encoding="utf-8")
        _change(changes, "good", cites="20260708T211355")
        assert find_change_citing("20260708T211355-x", changes) == ("good", False)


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
            "stage: [unclosed\nrequested_by: spec-agent (SCR 20261011T102747)\n",
            encoding="utf-8",
        )
        r = resolve_tracker_by_stem("20261011T102747-spec-agent-to-human", changes)
        assert r.verdict == LIVE
        assert r.unverifiable
        assert "broken-change" in r.evidence
        assert "does not parse" in r.evidence
        assert "no change declares this tracker" not in r.evidence
        with pytest.raises(TrackerResolutionError):
            write_system_resolution(tmp_path / "acks", "20261011T102747-x", r)

    def test_genuinely_absent_still_says_so(self, changes: Path):
        r = resolve_tracker_by_stem("20260101T000000-nobody-cites-me", changes)
        assert "no change declares this tracker" in r.evidence
        assert r.unverifiable

    def test_a_parseable_citation_is_unaffected(self, changes: Path):
        _change(changes, "fine", stage="spec-approved", cites="20261011T102747")
        r = resolve_tracker_by_stem("20261011T102747-x", changes)
        assert r.verdict == SATISFIED

    def test_live_from_the_by_stem_path_is_always_unverifiable(self, changes: Path):
        """The structural property: a linked tracker retires, so LIVE means 'cannot tell'.

        Guards the docstring claim. If someone makes LIVE-and-verifiable reachable
        here, the count a surface reports stops being a tautology and this test says so.
        """
        _change(changes, "in-flight", stage="spec-approved", cites="20260622T210351")
        assert resolve_tracker_by_stem("20260622T210351-x", changes).verdict == SATISFIED
        for stem in ("20260101T000000-absent", "20260102T000000-also-absent"):
            r = resolve_tracker_by_stem(stem, changes)
            assert r.verdict == LIVE and r.unverifiable
