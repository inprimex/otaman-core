"""program-crud-and-context-resolution 1.1 — the single-home program resolver.

Pins the precedence chain (explicit → cwd walk → picker → refusal), enumeration over
the orgs/<org>/programs layout with lifecycle state, and the init-advice-only-at-zero
refusal.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from otaman_core.program_context import (
    AmbiguousProgramError,
    ProgramContextError,
    enumerate_programs,
    program_of_path,
    resolve_program,
)


def _make_program(workspace: Path, org: str, program: str, *, state: str | None = None) -> Path:
    prog = workspace / "orgs" / org / "programs" / program
    prog.mkdir(parents=True, exist_ok=True)
    # a real program carries a meta dir with platform.yaml (+ bus) — the marker
    meta = prog / "meta"
    (meta / ".agents" / "bus").mkdir(parents=True, exist_ok=True)
    (meta / "platform.yaml").write_text("project: x\n", encoding="utf-8")
    if state is not None:
        reg = workspace / "orgs" / org / "config" / "lifecycle.yaml"
        reg.parent.mkdir(parents=True, exist_ok=True)
        # append this program's state entry (simple YAML; one line per program)
        existing = reg.read_text() if reg.exists() else "programs:\n"
        reg.write_text(existing + f"  {program}:\n    state: {state}\n")
    return prog


# --- enumeration -------------------------------------------------------------


def test_enumerate_lists_programs_with_state(tmp_path):
    _make_program(tmp_path, "acme", "alpha", state="active")
    _make_program(tmp_path, "acme", "beta", state="archived")
    _make_program(tmp_path, "other", "gamma")  # no registry entry -> active
    progs = enumerate_programs(tmp_path)
    assert [(p.org, p.name, p.state) for p in progs] == [
        ("acme", "alpha", "active"),
        ("acme", "beta", "archived"),
        ("other", "gamma", "active"),
    ]
    assert progs[1].archived is True


def test_enumerate_no_orgs_tree_is_empty(tmp_path):
    assert enumerate_programs(tmp_path) == []


# --- cwd walk ----------------------------------------------------------------


def test_program_of_path_walks_up_from_a_repo(tmp_path):
    prog = _make_program(tmp_path, "acme", "alpha", state="active")
    deep = prog / "some-repo" / "src"
    deep.mkdir(parents=True)
    found = program_of_path(deep)
    assert found is not None and found.name == "alpha" and found.org == "acme"


def test_program_of_path_outside_any_program_is_none(tmp_path):
    (tmp_path / "elsewhere").mkdir()
    assert program_of_path(tmp_path / "elsewhere") is None


# --- precedence --------------------------------------------------------------


def test_explicit_wins(tmp_path):
    _make_program(tmp_path, "acme", "alpha")
    _make_program(tmp_path, "acme", "beta")
    p = resolve_program(explicit="beta", workspace_root=tmp_path, cwd=tmp_path)
    assert p.name == "beta"


def test_explicit_miss_refuses_naming_programs(tmp_path):
    _make_program(tmp_path, "acme", "alpha")
    with pytest.raises(ProgramContextError) as ei:
        resolve_program(explicit="ghost", workspace_root=tmp_path)
    assert "ghost" in str(ei.value)
    assert [p.name for p in ei.value.programs] == ["alpha"]


def test_cwd_walk_used_when_no_explicit(tmp_path):
    prog = _make_program(tmp_path, "acme", "alpha", state="active")
    p = resolve_program(cwd=prog / "repo", workspace_root=tmp_path)
    assert p.name == "alpha"


def test_picker_used_when_not_in_a_program(tmp_path):
    _make_program(tmp_path, "acme", "alpha")
    _make_program(tmp_path, "acme", "beta")
    picked = []

    def picker(programs):
        picked.append([p.name for p in programs])
        return next(p for p in programs if p.name == "beta")

    p = resolve_program(cwd=tmp_path, workspace_root=tmp_path, picker=picker)
    assert p.name == "beta"
    assert picked == [["alpha", "beta"]]  # the picker saw the enumerated list


def test_picker_declining_falls_through_to_refusal(tmp_path):
    _make_program(tmp_path, "acme", "alpha")
    with pytest.raises(ProgramContextError):
        resolve_program(cwd=tmp_path, workspace_root=tmp_path, picker=lambda progs: None)


# --- refusal (init-advice-only-at-zero) --------------------------------------


def test_refusal_with_programs_lists_them_not_init(tmp_path):
    _make_program(tmp_path, "acme", "alpha")
    with pytest.raises(ProgramContextError) as ei:
        resolve_program(cwd=tmp_path, workspace_root=tmp_path)  # no picker = non-TTY
    msg = str(ei.value)
    assert "--program" in msg and "alpha" in msg
    assert "init" not in msg  # never advises init when programs exist


def test_refusal_with_zero_programs_advises_init(tmp_path):
    with pytest.raises(ProgramContextError) as ei:
        resolve_program(cwd=tmp_path, workspace_root=tmp_path)
    assert "otaman init" in str(ei.value)
    assert ei.value.programs == []


def test_debris_without_marker_is_not_a_program(tmp_path):
    # a dir under programs/ with no meta/platform.yaml is debris, not a program (cli #258)
    real = _make_program(tmp_path, "acme", "alpha")
    debris = tmp_path / "orgs" / "acme" / "programs" / "botched-copy"
    debris.mkdir(parents=True)
    (debris / "LICENSE").write_text("x", encoding="utf-8")
    names = [p.name for p in enumerate_programs(tmp_path)]
    assert names == ["alpha"]  # debris excluded
    assert program_of_path(debris) is None  # cwd walk does not resolve debris to a program
    assert real.exists()


# --- the same program name in two orgs ---------------------------------------


def _twins(tmp_path):
    return (
        _make_program(tmp_path, "beta", "demo"),
        _make_program(tmp_path, "alpha", "demo", state="archived"),
        _make_program(tmp_path, "beta", "solo"),
    )


def test_ambiguous_name_is_refused_with_both_candidates(tmp_path):
    beta, alpha, _ = _twins(tmp_path)
    with pytest.raises(AmbiguousProgramError) as ei:
        resolve_program(explicit="demo", workspace_root=tmp_path)
    err = ei.value
    assert isinstance(err, ProgramContextError)  # existing handlers still catch it
    assert err.requested == "demo"
    assert [(p.qualified_name, p.path) for p in err.programs] == [
        ("alpha/demo", alpha),
        ("beta/demo", beta),
    ]
    message = str(err)
    assert f"alpha/demo  {alpha}  [archived]" in message
    assert f"beta/demo  {beta}" in message
    assert "<org>/<name>" in message


def test_ambiguous_name_is_refused_even_from_inside_one_of_them(tmp_path):
    beta, _, _ = _twins(tmp_path)
    with pytest.raises(AmbiguousProgramError):
        resolve_program(explicit="demo", cwd=beta, workspace_root=tmp_path)


@pytest.mark.parametrize("org", ["alpha", "beta"])
def test_org_qualified_name_selects_that_program(tmp_path, org):
    _twins(tmp_path)
    found = resolve_program(explicit=f"{org}/demo", workspace_root=tmp_path)
    assert (found.org, found.name) == (org, "demo")


def test_unique_bare_name_and_qualified_form_both_work(tmp_path):
    _twins(tmp_path)
    for explicit in ("solo", "beta/solo"):
        assert resolve_program(explicit=explicit, workspace_root=tmp_path).name == "solo"


@pytest.mark.parametrize("explicit", ["alpha/solo", "ghost/demo", "/demo", "demo/", "a/b/demo"])
def test_wrong_qualified_name_is_an_ordinary_miss(tmp_path, explicit):
    _twins(tmp_path)
    with pytest.raises(ProgramContextError) as ei:
        resolve_program(explicit=explicit, workspace_root=tmp_path)
    assert not isinstance(ei.value, AmbiguousProgramError)
    assert "no program named" in str(ei.value)
