"""Critic session settings, the cost record, and "may a session start now"."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from otaman_core.critic_session import (
    COST_RECORD,
    CriticRecordError,
    finish_session,
    load_session_settings,
    may_start_session,
    read_critic_costs,
    release_session,
    reserve_session,
)
from otaman_core.spec_gate import record_critic_cost, total_critic_cost
from otaman_core.verification_gates import parse_verification_gates

_PROPOSAL = "20270101T000000-cli-agent-to-human-spec-change-request"


def _gates(root: Path, session: str | None = "{auto-start: true}") -> Path:
    block = f"    session: {session}\n" if session is not None else ""
    (root / "verification-gates.yaml").write_text(
        "roles: {core-agent: [critic]}\n"
        "hooks:\n"
        "  spec-proposal-critique:\n"
        "    primary: stakeholder-affected\n"
        "    fallback: role-based\n"
        "    target-role: critic\n" + block,
        encoding="utf-8",
    )
    return root


def _request(root, stem, *, revises=None, sender="cli-agent", folder="active", extra=""):
    path = root / ".agents" / "bus" / folder / f"{stem}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    line = f"revises: {revises}\n" if revises is not None else ""
    path.write_text(
        f"---\nid: {stem}\nfrom: {sender}\nto: human\ntype: spec-change-request\n"
        f"{line}{extra}---\n\n## Subject: t\n",
        encoding="utf-8",
    )
    return stem


def _filed(root, stem):
    if not list(root.glob(f".agents/bus/**/{stem}.md")):
        _request(root, stem)


def _reserve(root, critic="core-agent", pass_index=1, proposal=_PROPOSAL):
    _filed(root, proposal)
    return reserve_session(root, proposal, critic=critic, pass_index=pass_index)


def _lines(root):
    return [json.loads(x) for x in (root / COST_RECORD).read_text().splitlines()]


# -- settings ------------------------------------------------------------------


def test_defaults_when_turned_on(tmp_path):
    settings = load_session_settings(_gates(tmp_path))
    assert (settings.on, settings.model, settings.max_passes, settings.max_sessions) == (
        True,
        "haiku",
        2,
        4,
    )


@pytest.mark.parametrize("session", [None, "{}", "{auto-start: false}"])
def test_off_when_not_turned_on(tmp_path, session):
    decision = may_start_session(
        _gates(tmp_path, session), _PROPOSAL, critic="core-agent", pass_index=1
    )
    assert (decision.allowed, decision.code) == (False, "off")


@pytest.mark.parametrize(
    ("session", "named"),
    [
        ('{auto-start: "true"}', "'true'"),
        ("{auto-start: 1}", "auto-start"),
        ("yes-please", "yes-please"),
        ("null", "None"),
        ("{auto-start: true, model: gpt}", "'gpt'"),
        ("{auto-start: true, model: inherit}", "'inherit'"),
        ("{auto-start: true, max-passes: 3}", "max-passes"),
        ("{auto-start: true, max-sessions: -1}", "-1"),
        ('{auto-start: true, max-sessions: "0"}', "'0'"),
        ("{auto-start: true, max-sessions: false}", "False"),
        ("{auto-start: true, max-sessions: 1.5}", "1.5"),
        ("{auto-start: true, max-sessions: }", "None"),
        ("{auto-start: true, max-session: 1}", "max-session"),
        ("{auto-start: false, auto-start: true}", "written twice"),
    ],
)
def test_a_wrong_value_starts_nothing_and_is_named(tmp_path, session, named):
    decision = _reserve(_gates(tmp_path, session))
    assert (decision.allowed, decision.code) == (False, "bad-setting")
    assert named in decision.reason
    assert not (tmp_path / COST_RECORD).exists()


def test_a_wrong_session_value_does_not_break_critic_selection(tmp_path):
    data = yaml.safe_load(
        (_gates(tmp_path, "{max-sessions: -1}") / "verification-gates.yaml").read_text()
    )
    assert "spec-proposal-critique" in parse_verification_gates(data).hooks


@pytest.mark.parametrize("content", [b"hooks: [", b"\xff\xfe", b"surprise: 1\n"])
def test_an_unreadable_file_is_off_and_says_so(tmp_path, content):
    (tmp_path / "verification-gates.yaml").write_bytes(content)
    decision = _reserve(tmp_path)
    assert decision.code == "bad-setting" and "cannot be read or parsed" in decision.reason


def test_yaml_merge_keys_still_read(tmp_path):
    (tmp_path / "verification-gates.yaml").write_text(
        "roles: {core-agent: [critic]}\n"
        "hooks:\n"
        "  spec-proposal-critique:\n"
        "    primary: role-based\n"
        "    target-role: critic\n"
        "    session:\n"
        "      <<: {model: sonnet}\n"
        "      auto-start: true\n",
        encoding="utf-8",
    )
    settings = load_session_settings(tmp_path)
    assert (settings.on, settings.model) == (True, "sonnet")


def test_no_file_is_off(tmp_path):
    assert _reserve(tmp_path).code == "off"


def test_session_is_refused_on_any_other_hook():
    with pytest.raises(ValueError, match="unknown key"):
        parse_verification_gates(
            {
                "roles": {"a": ["critic"]},
                "hooks": {
                    "other": {"primary": "role-based", "target-role": "critic", "session": {}}
                },
            }
        )


def test_the_schema_accepts_the_block(tmp_path):
    jsonschema = pytest.importorskip("jsonschema")
    schema = yaml.safe_load(
        (
            Path(__file__).resolve().parents[1]
            / "src/otaman_core/schemas/verification-gates-schema.yaml"
        ).read_text(encoding="utf-8")
    )
    data = yaml.safe_load(
        (
            _gates(tmp_path, "{auto-start: true, model: haiku, max-passes: 1, max-sessions: 0}")
            / "verification-gates.yaml"
        ).read_text()
    )
    assert jsonschema.Draft7Validator(schema).is_valid(data)


# -- limits --------------------------------------------------------------------


def test_the_default_limit_is_four_across_passes(tmp_path):
    _gates(tmp_path)
    assert all(_reserve(tmp_path, f"a{i}").allowed for i in range(4))
    for critic, pass_index in (("a4", 1), ("a0", 2)):
        decision = _reserve(tmp_path, critic, pass_index)
        assert (decision.code, decision.allowed) == ("session-limit", False)
        assert "4" in decision.reason
    assert _reserve(tmp_path, "a0", proposal="another").allowed


def test_zero_is_no_limit(tmp_path):
    _gates(tmp_path, "{auto-start: true, max-sessions: 0}")
    assert all(_reserve(tmp_path, f"a{i}", p).allowed for i in range(5) for p in (1, 2))


def test_another_limit(tmp_path):
    _gates(tmp_path, "{auto-start: true, max-sessions: 1}")
    assert _reserve(tmp_path).allowed
    assert _reserve(tmp_path, "web-agent").code == "session-limit"


@pytest.mark.parametrize(("session", "bad"), [("", 3), (", max-passes: 1", 2), ("", 0)])
def test_the_pass_cap(tmp_path, session, bad):
    _gates(tmp_path, "{auto-start: true" + session + "}")
    assert _reserve(tmp_path, pass_index=bad).code == "pass-limit"


def test_a_critic_gets_a_pass_once(tmp_path):
    _gates(tmp_path)
    first = _reserve(tmp_path)
    finish_session(tmp_path, first.reservation, outcome="usage-limit")
    assert _reserve(tmp_path).code == "already-started"


def test_a_start_that_never_ran_uses_nothing(tmp_path):
    _gates(tmp_path, "{auto-start: true, max-sessions: 1}")
    release_session(tmp_path, _reserve(tmp_path).reservation)
    assert _lines(tmp_path) == []
    assert _reserve(tmp_path).allowed


def test_asking_reserves_nothing(tmp_path):
    _gates(tmp_path, "{auto-start: true, max-sessions: 1}")
    _filed(tmp_path, _PROPOSAL)
    for _ in range(2):
        assert may_start_session(tmp_path, _PROPOSAL, critic="core-agent", pass_index=1).allowed
    assert not (tmp_path / COST_RECORD).exists()


_RACER = """
import sys, time
from pathlib import Path
from otaman_core.critic_session import reserve_session
while not Path(sys.argv[3]).exists():
    time.sleep(0.005)
d = reserve_session(Path(sys.argv[1]), "p", critic=sys.argv[2], pass_index=1)
print(d.code)
"""


def test_two_starts_at_once_do_not_both_take_the_last_place(tmp_path):
    _gates(tmp_path, "{auto-start: true, max-sessions: 1}")
    _request(tmp_path, "p")
    go = tmp_path / "go"
    racers = [
        subprocess.Popen(
            [sys.executable, "-c", _RACER, str(tmp_path), f"agent-{i}", str(go)],
            stdout=subprocess.PIPE,
            text=True,
        )
        for i in range(8)
    ]
    go.touch()
    codes = sorted(r.communicate(timeout=60)[0].strip() for r in racers)
    assert codes == ["allowed"] + ["session-limit"] * 7
    assert len(_lines(tmp_path)) == 1


# -- the record ----------------------------------------------------------------


def test_one_line_per_session_with_unknown_numbers_as_null(tmp_path):
    _gates(tmp_path)
    decision = _reserve(tmp_path)
    assert decision.model == "haiku"
    assert _lines(tmp_path)[0]["outcome"] is None
    finish_session(
        tmp_path, decision.reservation, outcome="completed", session="s-1", input_tokens=10
    )
    (line,) = _lines(tmp_path)
    assert line["change"] == _PROPOSAL
    assert (line["critic"], line["pass"], line["model"], line["route"]) == (
        "core-agent",
        1,
        "haiku",
        None,
    )
    assert (line["input_tokens"], line["output_tokens"], line["usd"]) == (10, None, None)
    assert (line["outcome"], line["session"]) == ("completed", "s-1")
    assert line["at"].endswith("Z")
    assert read_critic_costs(tmp_path)[0].outcome == "completed"


def test_a_record_cannot_be_finished_twice_or_released_after(tmp_path):
    _gates(tmp_path)
    reservation = _reserve(tmp_path).reservation
    with pytest.raises(ValueError, match="outcome"):
        finish_session(tmp_path, reservation, outcome="done")
    finish_session(tmp_path, reservation, outcome="failed")
    for again in (
        lambda: finish_session(tmp_path, reservation, outcome="completed"),
        lambda: release_session(tmp_path, reservation),
        lambda: release_session(tmp_path, "nothing"),
    ):
        with pytest.raises(CriticRecordError):
            again()


@pytest.mark.parametrize("damage", ["{half", "[1]", '{"critic": "x"}'])
def test_a_damaged_record_starts_nothing(tmp_path, damage):
    _gates(tmp_path)
    (tmp_path / COST_RECORD).parent.mkdir(parents=True)
    (tmp_path / COST_RECORD).write_text(damage + "\n", encoding="utf-8")
    decision = _reserve(tmp_path)
    assert decision.code == "no-record" and "line 1" in decision.reason


def test_unknown_is_never_zero_in_a_total():
    known = record_critic_cost(
        "c", critic="a", pass_index=1, input_tokens=1, output_tokens=2, usd=0.5, at="t"
    )
    unknown = record_critic_cost(
        "c", critic="b", pass_index=1, input_tokens=1, output_tokens=None, usd=None, at="t"
    )
    assert total_critic_cost([known, unknown]) == {
        "invocations": 2,
        "input_tokens": 2,
        "output_tokens": None,
        "usd": None,
    }
