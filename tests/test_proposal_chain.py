"""``revises``: a refiled request is the same proposal, and shares its limit."""

from __future__ import annotations

import subprocess
import sys

import pytest
from test_critic_session import _RACER, _gates, _lines, _request

from otaman_core.critic_session import may_start_session, reserve_session
from otaman_core.proposal_chain import RevisionError, first_request_stem, request_chain
from otaman_core.validate_message import validate_message_content

_A = "20270101T000001-cli-agent-to-human-spec-change-request"
_B = "20270101T000002-cli-agent-to-human-spec-change-request"
_C = "20270101T000003-cli-agent-to-human-spec-change-request"


def _reserve(root, stem, critic="core-agent", pass_index=1):
    return reserve_session(root, stem, critic=critic, pass_index=pass_index)


def test_a_request_that_revises_nothing_is_its_own_first(tmp_path):
    _request(tmp_path, _A)
    assert first_request_stem(tmp_path, _A) == _A


@pytest.mark.parametrize("folder", ["active", "archive", "archive/2026-12"])
def test_the_chain_is_followed_into_the_archive(tmp_path, folder):
    _request(tmp_path, _A, folder=folder)
    _request(tmp_path, _B, revises=_A, folder="archive/2027-01")
    _request(tmp_path, _C, revises=_B)
    assert request_chain(tmp_path, _C) == [_C, _B, _A]
    assert first_request_stem(tmp_path, _C) == _A


def test_a_declared_bus_path_is_used(tmp_path):
    (tmp_path / "platform.yaml").write_text("communication: {bus_path: mail}\n")
    (tmp_path / ".agents/bus").mkdir(parents=True)
    _request(tmp_path, _A)
    (tmp_path / ".agents" / "bus").rename(tmp_path / "mail")
    assert first_request_stem(tmp_path, _A) == _A


@pytest.mark.parametrize(
    ("revises", "why"),
    [
        ("20270101T999999-nobody", "names no message"),
        ("''", "is not a message stem"),
        ("", "is not a message stem"),
        (f"[{_A}]", "is not a message stem"),
        ("../active/x", "is not a message stem"),
        (f"{_A}.md", "names no message"),
        (_A.upper(), "names no message"),
        (_B, "leads back to itself"),
    ],
)
def test_a_wrong_reference_is_refused_and_named(tmp_path, revises, why):
    _request(tmp_path, _A)
    _request(tmp_path, _B, revises=revises)
    with pytest.raises(RevisionError, match=why) as caught:
        first_request_stem(tmp_path, _B)
    assert str(caught.value.value) in str(caught.value)


def test_a_longer_loop_is_refused(tmp_path):
    _request(tmp_path, _A, revises=_C)
    _request(tmp_path, _B, revises=_A)
    _request(tmp_path, _C, revises=_B)
    with pytest.raises(RevisionError, match="leads back to itself"):
        first_request_stem(tmp_path, _C)


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("---\nfrom: cli-agent\ntype: info\n---\n", "is not a spec-change-request"),
        ("no front matter\n", "is not a spec-change-request"),
        ("---\nfrom: cli-agent\ntype: spec-change-request\nx-cc: true\n---\n", "CC copy"),
        ("---\nfrom: web-agent\ntype: spec-change-request\n---\n", "of web-agent, not of cli"),
        ("---\ntype: spec-change-request\n---\n", "of nobody"),
    ],
)
def test_what_is_named_must_be_the_same_proposers_request(tmp_path, text, why):
    _request(tmp_path, _B, revises=_A)
    (tmp_path / ".agents/bus/active" / f"{_A}.md").write_text(text, encoding="utf-8")
    with pytest.raises(RevisionError, match=why) as caught:
        first_request_stem(tmp_path, _B)
    assert caught.value.value == _A


def test_checking_a_reference_before_filing(tmp_path):
    _request(tmp_path, _A)
    assert first_request_stem(tmp_path, _A, proposer="cli-agent") == _A
    with pytest.raises(RevisionError, match="of cli-agent, not of web-agent"):
        first_request_stem(tmp_path, _A, proposer="web-agent")


# -- sessions ------------------------------------------------------------------


def test_refiling_does_not_reset_the_limit(tmp_path):
    _gates(tmp_path)
    _request(tmp_path, _A, folder="archive/2026-12")
    assert all(_reserve(tmp_path, _A, f"a{i}").allowed for i in range(4))
    _request(tmp_path, _B, revises=_A)
    decision = _reserve(tmp_path, _B, "a4")
    assert (decision.code, decision.proposal) == ("session-limit", _A)
    assert "4" in decision.reason
    assert may_start_session(tmp_path, _B, critic="a4", pass_index=1).code == "session-limit"


def test_the_passes_are_shared_and_recorded_under_the_first_stem(tmp_path):
    _gates(tmp_path)
    _request(tmp_path, _A)
    _request(tmp_path, _B, revises=_A)
    decision = _reserve(tmp_path, _B)
    assert (decision.allowed, decision.proposal) == (True, _A)
    assert [line["change"] for line in _lines(tmp_path)] == [_A]
    assert _reserve(tmp_path, _A).code == "already-started"
    assert _reserve(tmp_path, _A, pass_index=2).allowed


def test_two_requests_revising_the_same_one_share_its_limit(tmp_path):
    _gates(tmp_path, "{auto-start: true, max-sessions: 1}")
    _request(tmp_path, _A)
    _request(tmp_path, _B, revises=_A)
    _request(tmp_path, _C, revises=_A)
    assert _reserve(tmp_path, _B).allowed
    assert _reserve(tmp_path, _C, "web-agent").code == "session-limit"
    assert _reserve(tmp_path, _A, "web-agent").code == "session-limit"


def test_parallel_reservations_over_the_chain(tmp_path):
    _gates(tmp_path, "{auto-start: true, max-sessions: 2}")
    _request(tmp_path, _A)
    _request(tmp_path, _B, revises=_A)
    _request(tmp_path, _C, revises=_A)
    go = tmp_path / "go"
    racer = _RACER.replace('"p"', "sys.argv[4]")
    racers = [
        subprocess.Popen(
            [sys.executable, "-c", racer, str(tmp_path), f"agent-{i}", str(go), stem],
            stdout=subprocess.PIPE,
            text=True,
        )
        for i, stem in enumerate((_A, _B, _C) * 3)
    ]
    go.touch()
    codes = sorted(r.communicate(timeout=60)[0].strip() for r in racers)
    assert codes == ["allowed"] * 2 + ["session-limit"] * 7
    assert {line["change"] for line in _lines(tmp_path)} == {_A}


def test_a_wrong_reference_starts_nothing(tmp_path):
    _gates(tmp_path)
    _request(tmp_path, _A, sender="web-agent")
    _request(tmp_path, _B, revises=_A)
    decision = _reserve(tmp_path, _B)
    assert (decision.allowed, decision.code) == (False, "bad-reference")
    assert _A in decision.reason
    assert not (tmp_path / ".agents/usage").exists()
    assert _reserve(tmp_path, _C).code == "bad-reference"


# -- the writer ----------------------------------------------------------------


def _errors(revises, kind="spec-change-request"):
    return validate_message_content(
        f"---\nid: {_B}\nfrom: cli-agent\nto: human\ntype: {kind}\n"
        f"timestamp: 2027-01-01T00:00:00Z\nrevises: {revises}\n---\n\n## Subject: t\n\nbody\n"
    )[0]


def test_revises_is_accepted_on_a_request():
    assert _errors(_A) == []


@pytest.mark.parametrize("revises", ["", f"[{_A}]", "a/b", _B])
def test_a_malformed_revises_is_refused_when_writing(revises):
    assert any("revises" in e for e in _errors(revises))


def test_other_types_are_left_alone():
    assert _errors("[x]", kind="info") == []
