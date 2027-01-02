"""A proposal's sensitivity class: declared, carried through revisions, never dropped."""

from __future__ import annotations

import pytest

from otaman_core.proposal_chain import RevisionError
from otaman_core.sensitivity import (
    SensitivityError,
    declared_sensitivity_classes,
    proposal_sensitivity,
    sensitivity_to_file,
    validate_sensitivity,
)
from otaman_core.validate_message import validate_message_content
from otaman_core.verification_gates import (
    SelectionContext,
    parse_verification_gates,
    select_critics,
)

_GATES = """clearances: {cofounder-agent: [cofounder-only]}
roles: {core-agent: [critic], cofounder-agent: [critic]}
hooks:
  spec-proposal-critique:
    primary: role-based
    target-role: critic
    sensitivity-overrides: {legal: sensitivity-scoped}
"""
_A = "20270101T000001-cli-agent-to-human-spec-change-request"
_B = "20270101T000002-cli-agent-to-human-spec-change-request"
_C = "20270101T000003-cli-agent-to-human-spec-change-request"


@pytest.fixture
def root(tmp_path):
    (tmp_path / "verification-gates.yaml").write_text(_GATES)
    return tmp_path


def _request(root, stem, *, sender="cli-agent", revises=None, sensitivity=None, folder="active"):
    path = root / ".agents/bus" / folder / f"{stem}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    extra = f"revises: {revises}\n" if revises else ""
    extra += f"sensitivity: {sensitivity}\n" if sensitivity is not None else ""
    path.write_text(f"---\nfrom: {sender}\ntype: spec-change-request\n{extra}---\n")


def test_the_classes_are_the_ones_the_program_names(root):
    assert declared_sensitivity_classes(root) == {"cofounder-only", "legal"}
    assert validate_sensitivity(root, "legal") == "legal"


@pytest.mark.parametrize("value", ["cofounder_only", "", None, ["legal"]])
def test_an_undeclared_class_is_refused_and_the_classes_named(root, value):
    with pytest.raises(SensitivityError, match="cofounder-only, legal"):
        validate_sensitivity(root, value)


def test_without_a_file_there_are_no_classes(tmp_path):
    assert declared_sensitivity_classes(tmp_path) == set()
    assert sensitivity_to_file(tmp_path, sender="cli-agent") is None
    with pytest.raises(SensitivityError, match="none"):
        sensitivity_to_file(tmp_path, "legal", sender="cli-agent")


def test_an_unreadable_file_refuses_a_class(root):
    (root / "verification-gates.yaml").write_text("hooks: [\n")
    with pytest.raises(SensitivityError, match="cannot be read"):
        sensitivity_to_file(root, "legal", sender="cli-agent")


def test_a_filed_request(root):
    assert sensitivity_to_file(root, "legal", sender="cli-agent") == "legal"
    assert sensitivity_to_file(root, sender="cli-agent") is None


def test_a_revision_inherits_and_cannot_change_or_drop(root):
    _request(root, _A, sensitivity="cofounder-only", folder="archive/2026-12")
    kwargs = {"sender": "cli-agent", "revises": _A}
    assert sensitivity_to_file(root, **kwargs) == "cofounder-only"
    assert sensitivity_to_file(root, "cofounder-only", **kwargs) == "cofounder-only"
    with pytest.raises(SensitivityError, match="only human"):
        sensitivity_to_file(root, "legal", **kwargs)
    with pytest.raises(SensitivityError, match="only human"):
        sensitivity_to_file(root, drop=True, **kwargs)


def test_human_may_change_or_drop(root):
    _request(root, _A, sensitivity="cofounder-only")
    kwargs = {"sender": "human", "revises": _A}
    assert sensitivity_to_file(root, **kwargs) == "cofounder-only"
    assert sensitivity_to_file(root, "legal", **kwargs) == "legal"
    assert sensitivity_to_file(root, drop=True, **kwargs) is None
    with pytest.raises(SensitivityError, match="not both"):
        sensitivity_to_file(root, "legal", drop=True, **kwargs)


def test_an_agent_cannot_revise_anothers_request(root):
    _request(root, _A)
    with pytest.raises(RevisionError):
        sensitivity_to_file(root, sender="web-agent", revises=_A)


@pytest.mark.parametrize("edit", [None, "legal"])
def test_a_hand_written_revision_does_not_lose_the_class(root, edit):
    _request(root, _A, sensitivity="cofounder-only")
    _request(root, _B, revises=_A, sensitivity=edit)
    _request(root, _C, revises=_B)
    assert proposal_sensitivity(root, _C) == "cofounder-only"


def test_what_human_decided_is_carried_on(root):
    _request(root, _A, sensitivity="cofounder-only")
    _request(root, _B, sender="human", revises=_A)
    assert proposal_sensitivity(root, _B) is None
    _request(root, _C, sender="human", revises=_A, sensitivity="legal")
    assert proposal_sensitivity(root, _C) == "legal"


def test_a_revision_may_not_be_less_restricted_than_filed(root):
    _request(root, _A)
    _request(root, _B, revises=_A, sensitivity="legal")
    assert proposal_sensitivity(root, _B) == "legal"


@pytest.mark.parametrize("value", ["", "[legal]"])
def test_an_unreadable_value_is_not_read_as_unrestricted(root, value):
    _request(root, _A, sensitivity=value)
    with pytest.raises(SensitivityError, match="unreadable"):
        proposal_sensitivity(root, _A)


def test_a_broken_chain_is_not_read_as_unrestricted(root):
    _request(root, _B, revises=_A)
    with pytest.raises(ValueError, match="names no message"):
        proposal_sensitivity(root, _B)


def test_an_undeclared_class_on_a_filed_message_reaches_no_uncleared_critic(root):
    _request(root, _A, sensitivity="cofouder-only")
    value = proposal_sensitivity(root, _A)
    assert value == "cofouder-only"
    config = parse_verification_gates(
        __import__("yaml").safe_load((root / "verification-gates.yaml").read_text())
    )
    result = select_critics(
        config,
        "spec-proposal-critique",
        SelectionContext(proposer="cli-agent", sensitivity=value),
    )
    assert result.critics == ()


@pytest.mark.parametrize(("value", "ok"), [("legal", True), ("", False), ("[legal]", False)])
def test_the_writer_checks_the_shape(value, ok):
    errors = validate_message_content(
        f"---\nid: x\nfrom: cli-agent\nto: human\ntype: spec-change-request\n"
        f"timestamp: 2027-01-01T00:00:00Z\nsensitivity: {value}\n---\n\n## Subject: t\n\nb\n"
    )[0]
    assert (errors == []) is ok
