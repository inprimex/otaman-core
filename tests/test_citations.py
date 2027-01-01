"""Stage-1 citations: message stems, change ids, requirements and file paths."""

from __future__ import annotations

import subprocess

import pytest

from otaman_core.scr_template import render
from otaman_core.spec_gate import DEFAULT_REQUIRED_FIELDS, lint_proposal, proposal_from_scr

_STEM = "20260816T185233-cli-agent-to-human-fake-halt"
_REPOS = ["app", "specs", "gone"]


@pytest.fixture
def program(tmp_path):
    def write(path, text="x\n"):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    write(
        "meta/platform.yaml",
        "project: trial\n"
        "specs: {path: ../specs}\n"
        "repos:\n"
        "  - {name: app, path: ../app}\n"
        "  - {name: specs, path: ../specs}\n"
        "  - {name: gone, path: ../gone}\n",
    )
    write(f"meta/.agents/bus/archive/2026-08/{_STEM}.md")
    write("app/src/pkg/main.py", "a\nb\nc\n")
    write(
        "specs/openspec/specs/gate/spec.md",
        "### Requirement: the gate SHALL comment, never block\n",
    )
    (tmp_path / "specs/openspec/changes/live-change").mkdir(parents=True)
    (tmp_path / "specs/openspec/changes/archive/2026-08-20-old-change-superseded").mkdir(
        parents=True
    )
    for repo in ("app", "specs", "meta"):
        subprocess.run(["git", "init", "-q"], cwd=tmp_path / repo, check=True)
    return tmp_path / "meta"


def _lint(program, evidence, *, direction="fix it"):
    body = render(
        "t",
        sections={
            "problem": "p",
            "evidence": evidence,
            "impact": "low",
            "direction": direction,
            "scope": "this",
            "routing": "app",
            "workaround": "n/a because none",
        },
    )
    return lint_proposal(
        proposal_from_scr(body),
        platform_repos=_REPOS,
        program_root=program,
        # no outcome id exists before authoring, so the propose path does not ask
        required_fields=tuple(f for f in DEFAULT_REQUIRED_FIELDS if f != "outcome"),
    )


def _of(result, code):
    return [f.message for f in result.findings if f.code == code]


@pytest.mark.parametrize(
    "cited",
    [
        f"message {_STEM}.",
        "see 20260816T185233 and 20260816T185233-cli-agent...",
        "the change `live-change`, openspec/changes/old-change/tasks.md",
        "Requirement: the gate SHALL comment, never block (D1).",
        "`Requirement: the gate SHALL comment`",
        "app/src/pkg/main.py:3, pkg/main.py:1-3 and main.py",
        "we change `auto-start` to true, in a .yaml file",
    ],
)
def test_what_resolves_is_no_finding(program, cited):
    result = _lint(program, cited)
    assert result.findings == ()
    assert result.score == 100


@pytest.mark.parametrize(
    "cited",
    [
        "message 19990101T000000-nobody",
        "the change `no-such-change`",
        "openspec/changes/no-such-change/proposal.md",
        "Requirement: the gate SHALL refuse everything",
        "app/src/pkg/missing.py",
        "app/src/pkg/main.py:4",
        "pkg/main.py:400",
    ],
)
def test_what_does_not_resolve_is_a_finding(program, cited):
    result = _lint(program, cited)
    assert len(_of(result, "unresolved-citation")) == 1, result.findings
    assert result.score == 75


@pytest.mark.parametrize(
    "cited",
    [
        "https://example.org/app/src/pkg/missing.py",
        "PR #199 and cli #253",
        "~/.otaman/cost.jsonl",
        "gone/src/thing.py",
        "some/where/else.py",
    ],
)
def test_what_cannot_be_checked_is_said_and_costs_nothing(program, cited):
    result = _lint(program, cited)
    assert _of(result, "unresolved-citation") == []
    (note,) = _of(result, "citation-not-checked")
    assert note.startswith("not checked: ")
    assert result.score == 100


@pytest.mark.parametrize(
    "proposed",
    [
        "Requirement: the gate SHALL refuse everything",
        "add app/src/pkg/missing.py",
        "author openspec/changes/next-change/proposal.md",
        "New OpenSpec change: `next-change`",
    ],
)
def test_what_a_proposal_means_to_create_is_not_a_finding(program, proposed):
    result = _lint(program, "measured", direction=proposed)
    assert _of(result, "unresolved-citation") == []
    assert result.score == 100


def test_without_a_program_it_says_not_checked():
    result = lint_proposal(
        {"body": "message 19990101T000000-nobody"}, platform_repos=[], required_fields=()
    )
    assert [(f.code, f.level) for f in result.findings] == [("citation-not-checked", "info")]
    assert result.score == 100


@pytest.mark.parametrize(
    "cited",
    [
        # the start of a long name, then prose: where the name ends is unknown
        "Requirement: the gate SHALL comment, never refuse as this one does",
        "Requirement: the gate",
    ],
)
def test_a_requirement_whose_name_cannot_be_delimited_is_not_checked(program, cited):
    write = program.parent / "specs/openspec/specs/long/spec.md"
    write.parent.mkdir(parents=True)
    write.write_text(
        "### Requirement: the gate SHALL comment, never block, on any proposal\n", encoding="utf-8"
    )
    result = _lint(program, cited)
    assert _of(result, "unresolved-citation") == []
    assert result.score == 100
