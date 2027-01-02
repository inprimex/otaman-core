"""Level of mistake per kind, requirement sessions, and the critique's state."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from otaman_core.change_documents import (
    change_sensitivity,
    documents_digest,
    requirement_documents,
)
from otaman_core.critic_session import (
    COST_RECORD,
    finish_session,
    load_session_settings,
    may_start_session,
    read_critic_costs,
    release_session,
    reserve_session,
)
from otaman_core.requirement_critique import NOT_LOOKED_FOR, requirement_critique_state
from otaman_core.sensitivity import SensitivityError
from otaman_core.validate_message import HAND_SENDABLE_TYPES, validate_message_content
from otaman_core.verification_gates import parse_verification_gates

_NAME = "add-thing"


def _gates(root: Path, proposal=None, requirement="{auto-start: true}", policy=True) -> None:
    pick = "    primary: role-based\n    target-role: critic\n"
    text = (
        "clearances: {cofounder-agent: [cofounder-only]}\nroles: {core-agent: [critic]}\nhooks:\n"
    )
    text += "  spec-proposal-critique:\n" + pick
    if proposal:
        text += f"    session: {proposal}\n"
    if requirement:
        text += "  spec-requirement-critique:\n" + (pick if policy else "")
        text += f"    session: {requirement}\n"
    (root / "verification-gates.yaml").write_text(text, encoding="utf-8")


def _change(root: Path, *, stage="authored", **openspec) -> Path:
    folder = root / "specs" / "openspec" / "changes" / _NAME
    (folder / "specs" / "cap").mkdir(parents=True, exist_ok=True)
    data = {"stage": stage, "spec_owner": "spec-agent", **openspec}
    (folder / ".openspec.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    (folder / "proposal.md").write_text("why\n", encoding="utf-8")
    (folder / "tasks.md").write_text("- [ ] 1.1 do it\n", encoding="utf-8")
    (folder / "specs" / "cap" / "spec.md").write_text("SHALL\n", encoding="utf-8")
    return folder


def _edit(folder: Path, text="SHALL NOT\n") -> None:
    (folder / "specs" / "cap" / "spec.md").write_text(text, encoding="utf-8")


def _reserve(root, folder, critic="core-agent", **kwargs):
    return reserve_session(
        root, _NAME, critic=critic, kind="requirement", change_dir=folder, **kwargs
    )


def _request(root, stem, *, sender="cli-agent", sensitivity=None):
    path = root / ".agents/bus/active" / f"{stem}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    extra = f"sensitivity: {sensitivity}\n" if sensitivity else ""
    path.write_text(f"---\nfrom: {sender}\ntype: spec-change-request\n{extra}---\n")


def _result(root, *, verdict="fail", at="2027-01-02T12:00:00Z", text="", **more):
    path = root / ".agents/bus/active" / f"{at.replace(':', '')}-{verdict}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    front = {
        "type": "spec-requirement-critique-result",
        "change": _NAME,
        "verdict": verdict,
        "timestamp": at,
        "text": text,
        **more,
    }
    path.write_text(f"---\n{yaml.safe_dump(front)}---\n\n1. a finding\n", encoding="utf-8")


# -- settings ------------------------------------------------------------------


def test_defaults_per_kind(tmp_path):
    _gates(tmp_path, proposal="{auto-start: true}")
    proposal = load_session_settings(tmp_path)
    requirement = load_session_settings(tmp_path, kind="requirement")
    assert (proposal.level, proposal.model) == (2, "haiku")
    assert (requirement.level, requirement.model, requirement.max_passes) == (3, "sonnet", 2)


def test_an_old_file_reads_as_before_and_does_not_turn_requirements_on(tmp_path):
    _gates(tmp_path, proposal="{auto-start: true, model: opus}", requirement=None)
    proposal = load_session_settings(tmp_path)
    assert (proposal.on, proposal.model, proposal.level) == (True, "opus", 2)
    requirement = load_session_settings(tmp_path, kind="requirement")
    assert (requirement.on, requirement.model, requirement.problems) == (False, "sonnet", ())


@pytest.mark.parametrize("kind", ["proposal", "requirement"])
@pytest.mark.parametrize("level", ["4", "0", '"2"', "true", "null"])
def test_a_wrong_level_starts_nothing_and_is_named(tmp_path, kind, level):
    block = "{auto-start: true, level: " + level + "}"
    _gates(tmp_path, **{kind: block})
    settings = load_session_settings(tmp_path, kind=kind)
    assert not settings.on and "level" in settings.problems[0]


def test_max_sessions_is_not_a_requirement_key(tmp_path):
    _gates(tmp_path, requirement="{auto-start: true, max-sessions: 1}")
    assert "max-sessions" in load_session_settings(tmp_path, kind="requirement").problems[0]


@pytest.mark.parametrize(
    "broken",
    [
        "{session: {auto-start: true}}",
        "{primary: nonsense, session: {auto-start: true}}",
        "{primary: stakeholder-affected}",
        "{primary: role-based, target-role: critic, surprise: 1}",
        "not-a-mapping",
    ],
)
def test_a_broken_requirement_hook_does_not_break_the_other_gates(tmp_path, broken):
    data = yaml.safe_load(
        "roles: {core-agent: [critic]}\nhooks:\n"
        "  spec-proposal-critique: {primary: role-based, target-role: critic}\n"
        f"  spec-requirement-critique: {broken}\n"
    )
    config = parse_verification_gates(data)
    assert list(config.hooks) == ["spec-proposal-critique"]
    assert "spec-requirement-critique" in config.requirement_problem
    (tmp_path / "verification-gates.yaml").write_text(yaml.safe_dump(data))
    settings = load_session_settings(tmp_path, kind="requirement")
    assert not settings.on and settings.problems


def test_the_schema_accepts_both_blocks(tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    schema = Path(__file__).resolve().parents[1] / "src/otaman_core/schemas"
    schema = yaml.safe_load((schema / "verification-gates-schema.yaml").read_text("utf-8"))
    _gates(tmp_path, proposal="{level: 1}", requirement="{auto-start: true, level: 3}")
    data = yaml.safe_load((tmp_path / "verification-gates.yaml").read_text())
    assert jsonschema.Draft7Validator(schema).is_valid(data)


# -- sessions ------------------------------------------------------------------


def test_a_requirement_session_and_its_line(tmp_path):
    _gates(tmp_path)
    folder = _change(tmp_path)
    decision = _reserve(tmp_path, folder)
    assert (decision.allowed, decision.model, decision.level, decision.pass_index) == (
        True,
        "sonnet",
        3,
        1,
    )
    finish_session(tmp_path, decision.reservation, outcome="completed", usd=0.1)
    (line,) = read_critic_costs(tmp_path)
    assert (line.change, line.kind, line.level, line.model) == (_NAME, "requirement", 3, "sonnet")
    assert line.text == decision.text == documents_digest(requirement_documents(folder))


def test_two_sessions_a_change_over_all_its_texts(tmp_path):
    _gates(tmp_path)
    folder = _change(tmp_path)
    assert _reserve(tmp_path, folder).allowed
    assert _reserve(tmp_path, folder).code == "same-text"
    _edit(folder)
    assert _reserve(tmp_path, folder).pass_index == 2
    _edit(folder, "MAY\n")
    decision = _reserve(tmp_path, folder)
    assert decision.code == "session-limit" and "2" in decision.reason


def test_ticks_and_line_endings_are_not_new_text(tmp_path):
    folder = _change(tmp_path)
    before = documents_digest(requirement_documents(folder))
    (folder / "tasks.md").write_bytes(b"- [x] 1.1 do it\r\n")
    assert documents_digest(requirement_documents(folder)) == before


def test_a_start_that_never_ran_may_be_tried_again(tmp_path):
    _gates(tmp_path)
    folder = _change(tmp_path)
    release_session(tmp_path, _reserve(tmp_path, folder).reservation)
    assert _reserve(tmp_path, folder).pass_index == 1


def test_kinds_are_counted_apart(tmp_path):
    _gates(tmp_path, proposal="{auto-start: true, max-sessions: 1}")
    _request(tmp_path, "20270101T000000-cli-agent-to-human-spec-change-request")
    assert _reserve(tmp_path, _change(tmp_path)).allowed
    decision = reserve_session(
        tmp_path,
        "20270101T000000-cli-agent-to-human-spec-change-request",
        critic="core-agent",
        pass_index=1,
    )
    assert (decision.allowed, decision.level) == (True, 2)


@pytest.mark.parametrize(
    ("openspec", "critic", "code"),
    [
        ({"stage": "proposed"}, "core-agent", "not-authored"),
        ({"stage": "spec-approved"}, "core-agent", "not-authored"),
        ({"skip_specs": True}, "core-agent", "not-authored"),
        ({}, "spec-agent", "not-eligible"),
        ({"sensitivity": "cofounder-only"}, "core-agent", "not-eligible"),
        ({"sensitivity": ""}, "cofounder-agent", "not-eligible"),
        ({"scr_proposal_stem": "20270101T000000-gone"}, "core-agent", "not-eligible"),
    ],
)
def test_who_and_what_may_be_read(tmp_path, openspec, critic, code):
    _gates(tmp_path)
    decision = _reserve(tmp_path, _change(tmp_path, **openspec), critic)
    assert (decision.allowed, decision.code) == (False, code)
    assert not (tmp_path / COST_RECORD).exists()


def test_the_requests_class_cannot_be_lowered(tmp_path):
    _gates(tmp_path)
    stem = "20270101T000000-cli-agent-to-human-spec-change-request"
    _request(tmp_path, stem, sensitivity="cofounder-only")
    folder = _change(tmp_path, answers_trackers=[stem, "20270101T000001-x-spec-approval-pending"])
    openspec = yaml.safe_load((folder / ".openspec.yaml").read_text())
    assert change_sensitivity(tmp_path, openspec) == "cofounder-only"
    with pytest.raises(SensitivityError, match="different classes"):
        change_sensitivity(tmp_path, {**openspec, "sensitivity": "legal"})
    assert _reserve(tmp_path, folder, "core-agent").code == "not-eligible"
    assert _reserve(tmp_path, folder, "cli-agent").code == "not-eligible"
    assert _reserve(tmp_path, folder, "cofounder-agent").allowed


def test_off_is_the_answer_for_requirements_by_default(tmp_path):
    _gates(tmp_path, proposal="{auto-start: true}", requirement=None)
    decision = may_start_session(
        tmp_path, _NAME, critic="core-agent", kind="requirement", change_dir=_change(tmp_path)
    )
    assert decision.code == "off"


_RACER = """
import sys, time
from pathlib import Path
from otaman_core.critic_session import reserve_session
while not Path(sys.argv[3]).exists():
    time.sleep(0.005)
print(reserve_session(Path(sys.argv[1]), "add-thing", critic=sys.argv[4], kind="requirement",
                      change_dir=Path(sys.argv[2])).code)
"""


def test_parallel_notifications_start_one_session(tmp_path):
    _gates(tmp_path)
    folder, go = _change(tmp_path), tmp_path / "go"
    racers = [
        subprocess.Popen(
            [sys.executable, "-c", _RACER, str(tmp_path), str(folder), str(go), f"a{i}"],
            stdout=subprocess.PIPE,
            text=True,
        )
        for i in range(6)
    ]
    go.touch()
    codes = sorted(r.communicate(timeout=60)[0].strip() for r in racers)
    assert codes == ["allowed"] + ["same-text"] * 5


def test_a_line_from_before_this_field_is_a_proposals(tmp_path):
    path = tmp_path / COST_RECORD
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"id": "x", "change": "s", "critic": "a", "pass": 1}) + "\n")
    (line,) = read_critic_costs(tmp_path)
    assert (line.kind, line.level) == ("proposal", None)


# -- state ---------------------------------------------------------------------


def test_off_and_not_started(tmp_path):
    folder = _change(tmp_path)
    _gates(tmp_path, requirement=None)
    state = requirement_critique_state(tmp_path, folder)
    assert state.status == "not-run" and "not turned on" in state.reason
    assert state.not_looked_for == NOT_LOOKED_FOR
    _gates(tmp_path, requirement="{auto-start: true, level: 4}")
    assert "level" in requirement_critique_state(tmp_path, folder).reason
    _gates(tmp_path)
    assert "no critique" in requirement_critique_state(tmp_path, folder).reason


def test_running_then_unfinished(tmp_path):
    _gates(tmp_path)
    folder = _change(tmp_path)
    _reserve(tmp_path, folder)
    state = requirement_critique_state(tmp_path, folder)
    assert (state.status, state.level, state.model, state.usd) == ("running", 3, "sonnet", None)
    later = datetime.now(UTC) + timedelta(hours=1)
    state = requirement_critique_state(tmp_path, folder, now=later)
    assert state.status == "not-run" and "unfinished" in state.reason


def test_a_failed_session(tmp_path):
    _gates(tmp_path)
    folder = _change(tmp_path)
    finish_session(tmp_path, _reserve(tmp_path, folder).reservation, outcome="usage-limit")
    state = requirement_critique_state(tmp_path, folder)
    assert state.status == "not-run" and "usage-limit" in state.reason


def test_a_result_then_an_earlier_text_and_the_limit(tmp_path):
    _gates(tmp_path)
    folder = _change(tmp_path)
    decision = _reserve(tmp_path, folder)
    finish_session(tmp_path, decision.reservation, outcome="completed", usd=0.1)
    _result(tmp_path, text=decision.text, level=3, model="sonnet", **{"pass": 1})
    state = requirement_critique_state(tmp_path, folder)
    assert (state.status, state.verdict, state.pass_index, state.usd) == ("result", "fail", 1, 0.1)
    assert (state.earlier_text, state.reason) == (False, None)
    assert "a finding" in state.findings
    _edit(folder)
    _result(tmp_path, verdict="not-run", at="2099-01-01T00:00:00Z", reason="the limit of 2")
    state = requirement_critique_state(tmp_path, folder)
    assert (state.status, state.earlier_text) == ("result", True)
    assert state.reason == "the limit of 2"


def test_a_recorded_refusal_is_the_reason(tmp_path):
    _gates(tmp_path)
    folder = _change(tmp_path)
    _result(tmp_path, verdict="not-run", reason="no critic is cleared for cofounder-only")
    state = requirement_critique_state(tmp_path, folder)
    assert (state.status, state.reason) == ("not-run", "no critic is cleared for cofounder-only")


def test_a_damaged_record_is_named_and_costs_are_unknown(tmp_path):
    _gates(tmp_path)
    folder = _change(tmp_path)
    (tmp_path / COST_RECORD).parent.mkdir(parents=True)
    (tmp_path / COST_RECORD).write_text("{half\n")
    state = requirement_critique_state(tmp_path, folder)
    assert "critic-cost.jsonl" in state.reason and state.usd is None


def test_the_result_message_type():
    assert "spec-requirement-critique-result" not in HAND_SENDABLE_TYPES
    head = (
        "---\nid: x\nfrom: core-agent\nto: spec-agent\n"
        "type: spec-requirement-critique-result\ntimestamp: 2027-01-02T00:00:00Z\n"
    )
    tail = "---\n\n## Subject: t\n\nbody\n"
    ok = "change: c\nverdict: pass\nlevel: 3\nmodel: sonnet\npass: 1\ntext: abc\n"
    assert validate_message_content(head + ok + tail)[0] == []
    assert (
        validate_message_content(head + "change: c\nverdict: not-run\nreason: x\n" + tail)[0] == []
    )
    assert validate_message_content(head + "change: c\nverdict: pass\n" + tail)[0]
