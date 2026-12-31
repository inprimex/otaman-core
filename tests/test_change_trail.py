"""merged-change-trail 1.1-1.3 — the trail evaluator, its gate and the policy mode."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from otaman_core import change_trail as ct
from otaman_core.policy import (
    GIT_PACK_NARROW_ONLY,
    GIT_STANDARD_RULES,
    PolicyError,
    effective_policy,
)

FIX = "fix: alias\n\nSmall-fix: the launcher dropped the model alias\n"


def _eval(messages, paths, added=()):
    return ct.evaluate(messages, paths, added_paths=added)


class TestReason:
    def test_small_fix_passes(self):
        v = _eval([FIX], ["src/launcher.py"])
        assert v.ok and v.required
        assert v.small_fixes == ["the launcher dropped the model alias"]

    def test_change_line_passes(self):
        v = _eval(["feat: x\n\nChange: merged-change-trail"], ["src/a.py"])
        assert v.ok
        assert v.changes == ["merged-change-trail"]

    def test_no_line_is_a_finding(self):
        v = _eval(["fix: alias"], ["src/a.py"])
        assert not v.ok and v.required
        assert v.shipped == ["src/a.py"]

    def test_docs_and_tests_need_nothing(self):
        v = _eval(["docs: x"], ["docs/a.md", "tests/test_a.py", ".github/workflows/t.yml"])
        assert v.ok and not v.required

    @pytest.mark.parametrize(
        "paths",
        [
            ["pyproject.toml", "uv.lock"],
            ["web/package.json", "web/pnpm-lock.yaml"],
            ["requirements-dev.txt", "changelog.d/9.misc.md"],
        ],
    )
    def test_dependency_only_needs_nothing(self, paths):
        v = _eval(["build: bump"], paths)
        assert v.ok and not v.required

    def test_dependency_with_code_needs_a_line(self):
        assert not _eval(["build: bump"], ["uv.lock", "src/a.py"]).ok

    def test_first_of_three_commits_is_enough(self):
        v = _eval(["a\n\nChange: some-change", "b", "c"], ["src/a.py"])
        assert v.ok

    def test_squashed_message_keeps_the_line(self):
        squashed = "feat: x (#1)\n\n* a\n\nChange: some-change\n\n* b\n\n---------\n\nmore"
        assert ct.parse_trail([squashed]).changes == ["some-change"]


class TestParse:
    def test_line_must_start_with_the_prefix(self):
        lines = ct.parse_trail(["  Change: indented\nsee Change: inline\nchange: lower"])
        assert lines == ct.TrailLines()

    def test_empty_value_is_not_a_reason(self):
        assert ct.parse_trail(["Small-fix:\nChange:   "]) == ct.TrailLines()

    def test_several_changes_and_repeats(self):
        lines = ct.parse_trail(["Change: a\r\nChange: b", "Change: a"])
        assert lines.changes == ["a", "b"]

    def test_bad_name_does_not_cover_the_change(self):
        v = _eval(["Change: the default is now 30s"], ["src/a.py"])
        assert not v.ok
        assert v.malformed_changes == ["the default is now 30s"]
        assert "not a change name" in v.reason


class TestNotSmall:
    @pytest.mark.parametrize(
        "path",
        [
            "src/otaman_core/schemas/platform-schema.yaml",
            "schemas/a.json",
            "api/contracts/a.ts",
            "api/users.openapi.yaml",
            "api/users.swagger.yml",
            "proto/a.proto",
            "openspec/changes/x/tasks.md",
        ],
    )
    def test_contract_schema_and_spec_files(self, path):
        v = _eval(["Small-fix: add a field"], [path])
        assert not v.ok
        assert v.not_small == [path]
        assert path in v.reason and "otaman propose" in v.reason

    @pytest.mark.parametrize("kind", ["feature", "removal"])
    def test_added_fragment(self, kind):
        fragment = f"changelog.d/500.{kind}.md"
        v = _eval([FIX], ["src/a.py", fragment], added=[fragment])
        assert not v.ok
        assert v.not_small == [fragment]

    def test_fix_fragment_is_small(self):
        fragment = "changelog.d/500.fix.md"
        assert _eval([FIX], ["src/a.py", fragment], added=[fragment]).ok

    def test_removing_an_old_feature_fragment_is_small(self):
        assert _eval([FIX], ["src/a.py", "changelog.d/1.feature.md"]).ok

    def test_change_line_lifts_the_rule(self):
        v = _eval(["Small-fix: x", "Change: add-field"], ["schemas/a.json"])
        assert v.ok and v.not_small == []

    def test_a_directory_name_is_not_a_file_name(self):
        assert not ct.is_contract_path("src/schemas")
        assert not ct.is_contract_path("src/schemas.py")


class TestMode:
    def test_shipped_as_warn_and_not_narrow_only(self):
        assert GIT_STANDARD_RULES["change_trail"] == {"mode": "warn"}
        assert "change_trail" not in GIT_PACK_NARROW_ONLY

    def test_program_with_no_setting_gets_warn(self, tmp_path: Path):
        effective, violations = effective_policy(tmp_path, {}, "git")
        assert ct.resolve_change_trail_mode(effective.rules) == "warn"
        assert violations == []

    def test_policy_file_written_before_this_rule_gets_warn(self):
        assert ct.resolve_change_trail_mode({"force_push_forbidden": True}) == "warn"

    @pytest.mark.parametrize(
        ("value", "mode"), [("off", "off"), (False, "off"), ("block", "block"), (None, "warn")]
    )
    def test_values(self, value, mode):
        assert ct.resolve_change_trail_mode({"change_trail": {"mode": value}}) == mode

    @pytest.mark.parametrize("block", [{"mode": "blocking"}, {"mode": True}, "block"])
    def test_bad_values_are_refused(self, block):
        with pytest.raises(PolicyError):
            ct.resolve_change_trail_mode({"change_trail": block})


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _commit(repo: Path, message: str, *files: str) -> None:
    for name in files:
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(message, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _git(tmp_path, "init", "-b", "main")
    _commit(tmp_path, "base", "src/a.py", "schemas/old.json")
    _git(tmp_path, "switch", "-c", "work")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _run(*args: str) -> int:
    return ct.main(["--check", "--base", "main", *args])


class TestGate:
    def test_block_refuses_and_prints_both_forms(self, repo, capsys):
        _commit(repo, "fix: x", "src/b.py")
        assert _run("--mode", "block") == 3
        err = capsys.readouterr().err
        assert "Change: <spec change name>" in err and "Small-fix: <reason>" in err

    @pytest.mark.parametrize("mode", [["--mode", "warn"], []])
    def test_warn_is_the_default_and_succeeds(self, repo, capsys, mode):
        _commit(repo, "fix: x", "src/b.py")
        assert _run(*mode) == 0
        assert "WARNING" in capsys.readouterr().out

    def test_line_in_one_commit_passes(self, repo):
        _commit(repo, "fix: x\n\nSmall-fix: typo — ünïcode", "src/b.py")
        _commit(repo, "more", "src/c.py")
        assert _run("--mode", "block") == 0

    def test_renaming_a_schema_is_not_small(self, repo, capsys):
        _git(repo, "mv", "schemas/old.json", "moved.json")
        _git(repo, "commit", "-m", "Small-fix: move")
        assert _run("--mode", "block") == 3
        assert "schemas/old.json" in capsys.readouterr().err

    def test_added_feature_fragment_is_not_small(self, repo):
        _commit(repo, "Small-fix: x", "src/b.py", "changelog.d/1.feature.md")
        assert _run("--mode", "block") == 3

    def test_base_that_moved_on_adds_nothing(self, repo):
        _commit(repo, "docs: x", "docs/a.md")
        _git(repo, "switch", "main")
        _commit(repo, "someone else", "src/other.py")
        _git(repo, "switch", "work")
        change, err = ct.read_change("main")
        assert err is None
        assert change.changed_paths == ["docs/a.md"]
        assert [m.strip() for m in change.commit_messages] == ["docs: x"]

    @pytest.mark.parametrize("mode", ["warn", "block"])
    def test_unreadable_base_is_not_a_pass(self, repo, capsys, mode):
        assert ct.main(["--check", "--base", "nope", "--mode", mode]) == 2
        assert "not checked" in capsys.readouterr().err

    def test_off_reads_nothing(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        assert ct.main(["--check", "--base", "nope", "--mode", "off"]) == 0
