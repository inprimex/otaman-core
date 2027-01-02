"""One reading of a change's outcome id, and the gates that check it."""

from __future__ import annotations

from pathlib import Path

import pytest

from otaman_core.outcome_link import outcome_ref
from otaman_core.spec_gate import lint_proposal, proposal_from_scr
from otaman_core.spec_lifecycle import (
    SpecPolicy,
    check_archive_gate,
    check_dispatch_gate,
    check_dispatch_gate_at,
    check_merge_gate,
    check_outcome_link,
)

_BLOCK = SpecPolicy(enforcement="block")
_APPROVED = {"stage": "spec-approved", "approved_by": "h", "scr_approved_by": "h"}

_DECLARED = """outcomes:
- {id: JTBD-1-ready, status: Approved, chosen-solution: SOL-1}
- {id: JTBD-2-draft, status: Drafting}
- {id: JTBD-3-backlog, status: Backlog}
- {id: JTBD-4-unsolved, status: Approved}
- {id: JTBD-5-progress, status: In-Progress, chosen-solution: SOL-2}
- {id: JTBD-6-retired, status: Retired, chosen-solution: SOL-3}
"""
_DELIVERED = """outcomes:
- {id: JTBD-7-done, status: Done}
- {id: JTBD-8-partial, status: Done-Partial}
"""


@pytest.fixture(autouse=True)
def _no_strategy_override(monkeypatch):
    monkeypatch.delenv("OTAMAN_STRATEGY_DIR", raising=False)


@pytest.fixture
def program(tmp_path):
    root = tmp_path / "meta"
    register = tmp_path / "strategy" / "outcomes"
    root.mkdir()
    register.mkdir(parents=True)
    (root / "platform.yaml").write_text(
        "repos: [{name: strategy, path: ../strategy}]\n"
        "program:\n  registries: {strategy_repo: strategy}\n"
        "  processes: {outcomes: {path: outcomes/outcomes-declared.yaml}}\n"
    )
    (register / "outcomes-declared.yaml").write_text(_DECLARED)
    (register / "outcomes-delivered.yaml").write_text(_DELIVERED)
    return root


def _change(outcome_id=None, **more):
    change = {**_APPROVED, **more}
    if outcome_id is not None:
        change["outcome-id"] = outcome_id
    return change


def _gates(change, **kwargs):
    return [
        gate(change, _BLOCK, **kwargs)
        for gate in (check_merge_gate, check_dispatch_gate, check_archive_gate)
    ]


# -- the reader ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"outcome-id": "JTBD-1-login", "outcome": "users can log in"}, "JTBD-1-login"),
        ({"outcome": "users can log in"}, None),
        ({"outcome": "JTBD-1-login"}, "JTBD-1-login"),
        ({"outcome-id": "", "outcome": "JTBD-1-login"}, "JTBD-1-login"),
        ({"outcome-id": "some prose", "outcome": "JTBD-1-login"}, "some prose"),
        ({}, None),
        ({"outcome": ["JTBD-1"]}, None),
    ],
)
def test_the_id_of_a_change(change, expected):
    assert outcome_ref(change).outcome_id == expected


def test_two_ids_are_named():
    ref = outcome_ref({"outcome-id": "JTBD-1-a", "outcome": "JTBD-2-b"})
    assert ref.outcome_id == "JTBD-1-a"
    assert "JTBD-1-a" in ref.disagreement and "JTBD-2-b" in ref.disagreement


def test_stage_1_reads_the_same_id():
    assert proposal_from_scr("", {"outcome": "users can log in"})["outcome"] == ""
    assert proposal_from_scr("", {"outcome": "JTBD-1-a"})["outcome"] == "JTBD-1-a"


@pytest.mark.parametrize(
    ("openspec", "named"),
    [
        (None, False),
        ({"stage": "proposed"}, False),
        ({"stage": "authored"}, True),
        ({}, True),
    ],
)
def test_a_change_not_yet_authored_is_not_scored_down(openspec, named):
    result = lint_proposal(proposal_from_scr("## Subject: t\n", openspec), platform_repos=[])
    assert any(f.field == "outcome" for f in result.findings) is named


def test_stage_1_names_two_ids():
    openspec = {"stage": "authored", "outcome-id": "JTBD-1-a", "outcome": "JTBD-2-b"}
    result = lint_proposal(proposal_from_scr("", openspec), platform_repos=[])
    assert [f.level for f in result.findings if f.code == "outcome-disagreement"] == ["info"]


# -- the gates -----------------------------------------------------------------


def test_a_missing_id_is_refused_by_all_three(program):
    for decision in _gates(_change(), program_root=program):
        assert not decision.allowed
        assert "outcome-id" in " ".join(decision.violations)


def test_prose_is_not_a_link(program):
    assert not check_merge_gate(
        _change(outcome="users can log in"), _BLOCK, program_root=program
    ).allowed


def test_an_unknown_id_is_refused_and_named(program):
    for decision in _gates(_change("JTBD-99-nobody"), program_root=program):
        assert not decision.allowed
        assert "JTBD-99-nobody" in " ".join(decision.violations)


@pytest.mark.parametrize(
    ("outcome_id", "lacks"),
    [
        ("JTBD-2-draft", "Drafting"),
        ("JTBD-3-backlog", "Backlog"),
        ("JTBD-4-unsolved", "without a chosen solution"),
        ("JTBD-6-retired", "Retired"),
    ],
)
def test_an_outcome_not_ready_is_reported_not_refused(program, outcome_id, lacks):
    for decision in _gates(_change(outcome_id), program_root=program):
        assert decision.allowed and not decision.waived
        assert outcome_id in " ".join(decision.notices) and lacks in " ".join(decision.notices)


@pytest.mark.parametrize(
    "outcome_id", ["JTBD-1-ready", "JTBD-5-progress", "JTBD-7-done", "JTBD-8-partial"]
)
def test_ready_and_delivered_pass_silently(program, outcome_id):
    for decision in _gates(_change(outcome_id), program_root=program):
        assert decision.allowed and not decision.notices


def test_an_unreadable_register_is_not_checked_but_a_missing_id_is_refused(program):
    (program.parent / "strategy/outcomes/outcomes-declared.yaml").unlink()
    decision = check_merge_gate(_change("JTBD-2-draft"), _BLOCK, program_root=program)
    assert decision.allowed and "not checked" in " ".join(decision.notices)
    assert not check_merge_gate(_change(), _BLOCK, program_root=program).allowed
    # found in a readable file: still judged
    assert check_outcome_link(_change("JTBD-7-done"), program_root=program).status == "ok"


def test_a_program_without_a_register_is_untaxed(program):
    (program / "platform.yaml").write_text("repos: []\n")
    for decision in _gates(_change(), program_root=program, jtbd_enabled=True):
        assert decision.allowed and not decision.notices


def test_an_unreadable_platform_file_refuses_nothing_by_itself(program):
    (program / "platform.yaml").write_text("repos: [\n")
    decision = check_merge_gate(_change(), _BLOCK, program_root=program)
    assert decision.allowed and "not checked" in " ".join(decision.notices)
    assert not check_merge_gate(_change(), _BLOCK, program_root=program, jtbd_enabled=True).allowed


@pytest.mark.parametrize(
    "change",
    [
        {"stage": "proposed", "scr_approved_by": "h"},
        {"stage": "approved", "scr_approved_by": "h"},
        {"scr_approved_by": "h"},
        {**_APPROVED, "skip_specs": True},
    ],
)
def test_before_authored_and_research_are_not_asked(program, change):
    assert check_outcome_link(change, program_root=program).status == "skipped"


def test_authored_is_asked(program):
    change = {"stage": "authored", "scr_approved_by": "h"}
    decision = check_merge_gate(change, _BLOCK, program_root=program)
    assert not decision.allowed and len(decision.violations) == 1


def test_a_delta_free_change_is_asked_too(program):
    for gate in (check_merge_gate, check_archive_gate):
        assert not gate(_change(), _BLOCK, program_root=program, has_capability_delta=False).allowed


def test_warn_mode_proceeds_loudly(program):
    decision = check_merge_gate(_change(), SpecPolicy(enforcement="warn"), program_root=program)
    assert decision.allowed and decision.waived


def test_callers_that_pass_nothing_are_not_refused_anything_new():
    for decision in _gates(_change()):
        assert decision.allowed and not decision.notices


def test_a_job_without_a_program_refuses_a_missing_id_only():
    assert not check_merge_gate(_change(), _BLOCK, jtbd_enabled=True).allowed
    decision = check_merge_gate(_change("JTBD-9-x"), _BLOCK, jtbd_enabled=True)
    assert decision.allowed and "not checked" in " ".join(decision.notices)


def test_the_file_reading_dispatch_gate_takes_the_program(program, tmp_path):
    path = Path(tmp_path) / ".openspec.yaml"
    path.write_text("stage: spec-approved\n")
    assert not check_dispatch_gate_at(path, _BLOCK, program_root=program).allowed
    assert check_dispatch_gate_at(path, _BLOCK).allowed
