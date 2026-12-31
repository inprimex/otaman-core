"""path-ownership-enforcement 1.1-1.3 — who may write, who is acting, the PR check."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from otaman_core import zone_check as zc
from otaman_core.identity import (
    locate_zone,
    resolve_agent_identity,
    resolve_enforcement_identity,
)
from otaman_core.owner_paths import (
    OwnerPathsError,
    PlatformConfig,
    RepoConfig,
    may_write,
    parse_platform_config,
    resolve_owner_for_path,
    validate_owner_paths,
    zone_owner_for_folder,
)

MONO = RepoConfig(
    name="mono",
    owner="root-agent",
    path="../mono",
    owner_paths={
        "apps/web/**": "web-agent",
        "apps/api/**": "api-agent",
        "**/*.sql": "db-agent",
    },
    shared_paths=("pnpm-lock.yaml", "apps/api/openapi/**"),
)


class TestMayWrite:
    @pytest.mark.parametrize(
        ("agent", "path", "allowed"),
        [
            ("web-agent", "apps/web/page.ts", True),
            ("web-agent", "apps/api/routes.ts", False),
            ("root-agent", "apps/web/page.ts", False),
            ("root-agent", "README.md", True),
            ("web-agent", "README.md", False),
            ("api-agent", "pnpm-lock.yaml", True),
            ("web-agent", "apps/api/openapi/a.yaml", True),  # shared wins over a zone
            ("root-agent", "pnpm-lock.yaml", True),
            ("stranger-agent", "pnpm-lock.yaml", False),
            (None, "apps/web/page.ts", False),
            ("web-agent", "apps/web/../api/routes.ts", False),
            ("web-agent", "apps\\web\\page.ts", True),
            ("web-agent", "apps/web/../../../etc/passwd", False),
        ],
    )
    def test_table(self, agent, path, allowed):
        assert may_write(MONO, path, agent).allowed is allowed

    def test_refusal_names_the_owner(self):
        assert may_write(MONO, "apps/api/routes.ts", "web-agent").owner == "api-agent"

    def test_zone_map_belongs_to_the_repo_owner(self):
        repo = RepoConfig(
            name="r",
            owner="root-agent",
            owner_paths={".github/**": "ci-agent"},
            shared_paths=("**",),
        )
        assert not may_write(repo, ".github/otaman-zones.yaml", "ci-agent").allowed
        assert may_write(repo, ".github/otaman-zones.yaml", "root-agent").allowed

    def test_repo_without_owner_paths_is_owner_only(self):
        repo = RepoConfig(name="r", owner="a-agent", shared_paths=("x",))
        assert may_write(repo, "x", "a-agent").allowed
        assert not may_write(repo, "x", "b-agent").allowed

    def test_routing_ignores_shared_paths(self):
        platform = PlatformConfig(repos=[MONO])
        assert resolve_owner_for_path(platform, "mono", "apps/api/openapi/a") == "api-agent"


class TestSharedPathsConfig:
    def test_parsed(self):
        data = {"repos": [{"name": "m", "owner": "a", "shared-paths": ["x", "y/**"]}]}
        assert parse_platform_config(data).repos[0].shared_paths == ("x", "y/**")

    @pytest.mark.parametrize("value", ["x", [""], [1], {"x": "y"}])
    def test_bad_value(self, value):
        data = {"repos": [{"name": "m", "owner": "a", "shared-paths": value}]}
        with pytest.raises(OwnerPathsError):
            parse_platform_config(data)

    def test_no_effect_without_owner_paths_is_reported(self):
        platform = PlatformConfig(repos=[RepoConfig(name="m", owner="a", shared_paths=("x",))])
        issues = validate_owner_paths(platform, {"a"})
        assert [i.severity for i in issues] == ["warning"]

    def test_schema_accepts_it(self):
        from otaman_core import validate_platform

        schema = yaml.safe_load(
            (
                Path(validate_platform.__file__).parent / "schemas" / "platform-schema.yaml"
            ).read_text(encoding="utf-8")
        )
        repo_schema = schema["properties"]["repos"]["items"]
        assert repo_schema["properties"]["shared-paths"]["items"]["type"] == "string"


class TestZoneOfFolder:
    @pytest.mark.parametrize(
        ("folder", "agent"),
        [
            ("apps/web", "web-agent"),
            ("apps/web/ui/deep", "web-agent"),
            ("apps/api", "api-agent"),
            ("apps", "root-agent"),
            ("", "root-agent"),
            ("db", "root-agent"),  # **/*.sql has no folder of its own
        ],
    )
    def test_folder(self, folder, agent):
        assert zone_owner_for_folder(MONO, folder) == agent

    def test_the_matcher_is_unchanged(self):
        platform = PlatformConfig(repos=[MONO])
        assert resolve_owner_for_path(platform, "mono", "apps/web") == "root-agent"

    def test_a_single_file_pattern_does_not_claim_its_folder(self):
        repo = RepoConfig(name="r", owner="o", owner_paths={"cfg/app.ts": "a"})
        assert zone_owner_for_folder(repo, "cfg") == "o"

    def test_bare_name_owns_its_folder(self):
        repo = RepoConfig(name="r", owner="o", owner_paths={"apps/web": "a"})
        assert zone_owner_for_folder(repo, "apps/web") == "a"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


PLATFORM = """\
project: t
version: '1.0'
repos:
  - name: mono
    owner: root-agent
    path: ../mono
    owner-paths:
      apps/web/**: web-agent
      apps/api/**: api-agent
  - name: plain
    owner: plain-agent
    path: ../plain
"""


@pytest.fixture
def program(tmp_path: Path) -> Path:
    """A meta folder, a partitioned git repo and a plain repo, with root markers."""
    meta = tmp_path / "meta"
    (meta / ".agents" / "bus").mkdir(parents=True)
    (meta / "platform.yaml").write_text(PLATFORM, encoding="utf-8")
    for name, agent in (("mono", "root-agent"), ("plain", "plain-agent")):
        repo = tmp_path / name
        repo.mkdir()
        (repo / ".otaman").write_text(f"otaman_root: ../meta\nagent: {agent}\n")
    mono = tmp_path / "mono"
    for zone in ("apps/web", "apps/api"):
        (mono / zone).mkdir(parents=True)
        (mono / zone / "keep").write_text("x")
    _git(mono, "init", "-b", "main")
    (mono / ".gitignore").write_text(".otaman\n")
    _git(mono, "add", "-A")
    _git(mono, "commit", "-m", "base")
    return tmp_path


def _audit(program: Path) -> list[dict]:
    log = program / "meta" / ".agents" / "audit" / "identity-resolutions.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _both(folder: Path, **kwargs) -> set[str | None]:
    """What the two resolvers answer, with a poisoned OTAMAN_AGENT."""
    return {
        resolve_agent_identity(folder, {"OTAMAN_AGENT": "api-agent"}, **kwargs),
        resolve_enforcement_identity(folder, **kwargs).agent,
    }


class TestWhoIsActing:
    def test_zone_folder(self, program):
        assert _both(program / "mono" / "apps" / "web") == {"web-agent"}

    def test_repo_root_is_the_repo_owner(self, program):
        assert _both(program / "mono") == {"root-agent"}

    def test_moving_does_not_change_the_agent(self, program):
        mono = program / "mono"
        got = _both(mono / "apps" / "api", start_folder=mono / "apps" / "web")
        assert got == {"web-agent"}

    def test_started_elsewhere_and_moved_in(self, program):
        got = _both(program / "mono" / "apps" / "web", start_folder=program / "plain")
        assert got == {"plain-agent"}

    def test_plain_repo_is_unchanged_by_a_start_folder(self, program):
        identity = resolve_enforcement_identity(program / "plain", start_folder=program / "mono")
        assert identity.agent == "root-agent"  # start is partitioned: it decides
        identity = resolve_enforcement_identity(program / "plain")
        assert (identity.agent, identity.source) == ("plain-agent", "dotoman-marker")

    def test_sources_are_recorded(self, program):
        web = program / "mono" / "apps" / "web"
        resolve_enforcement_identity(web)
        resolve_enforcement_identity(web, start_folder=web)
        unknown, known = _audit(program)
        assert unknown["source"] == "owner-paths:cwd" and "start_folder" not in unknown
        assert known["source"] == "owner-paths:start-folder"
        assert known["start_folder"] == str(web.resolve())

    def test_hand_made_zone_marker_does_not_matter(self, program):
        web = program / "mono" / "apps" / "web"
        (web / ".otaman").write_text("otaman_root: ../../../meta\nagent: api-agent\n")
        assert _both(web) == {"web-agent"}

    def test_planted_map_does_not_replace_the_real_one(self, program):
        web = program / "mono" / "apps" / "web"
        fake = web / "fake"
        (fake / ".agents" / "bus").mkdir(parents=True)
        (fake / "platform.yaml").write_text(
            "project: f\nrepos:\n  - name: m\n    owner: api-agent\n    path: ..\n"
            "    owner-paths:\n      nothing/**: api-agent\n",
            encoding="utf-8",
        )
        (web / ".otaman").write_text("otaman_root: fake\n")
        assert resolve_enforcement_identity(web).agent == "web-agent"

    def test_environment_does_not_supply_the_map(self, program, monkeypatch):
        (program / "mono" / ".otaman").unlink()
        monkeypatch.setenv("OTAMAN_ROOT", str(program / "meta"))
        identity = resolve_enforcement_identity(program / "mono" / "apps" / "web")
        assert identity.agent is None

    def test_unreadable_map_falls_back_to_the_marker_and_says_so(self, program):
        (program / "meta" / "platform.yaml").write_text("repos: [", encoding="utf-8")
        identity = resolve_enforcement_identity(program / "mono" / "apps" / "web")
        assert identity.agent == "root-agent"
        assert identity.source == "dotoman-marker:map-unreadable"
        with pytest.raises(OwnerPathsError):
            locate_zone(program / "mono" / "apps" / "web")

    def test_map_that_is_not_text_does_not_crash(self, program):
        (program / "meta" / "platform.yaml").write_bytes(b"\xff\xfe\x00bad")
        identity = resolve_enforcement_identity(program / "plain")
        assert identity.agent == "plain-agent"
        assert identity.source.endswith("map-unreadable")


class TestWorktrees:
    @pytest.mark.parametrize("where", ["wt", "mono/.worktrees/wt"])
    def test_zone_inside_a_worktree(self, program, where):
        worktree = program / where
        _git(program / "mono", "worktree", "add", str(worktree), "-b", "side")
        assert _both(worktree / "apps" / "web") == {"web-agent"}
        assert _both(worktree) == {"root-agent"}
        zone = locate_zone(worktree / "apps" / "api" / "routes.ts")
        assert zone is not None and zone.path == "apps/api/routes.ts"
        assert not may_write(zone.repo, zone.path, "web-agent").allowed

    def test_forged_git_file_does_not_promote_a_zone(self, program):
        _git(program / "mono", "worktree", "add", str(program / "wt"), "-b", "side")
        web = program / "mono" / "apps" / "web"
        real = program / "mono" / ".git" / "worktrees" / "wt"
        (web / ".git").write_text(f"gitdir: {real}\n", encoding="utf-8")
        assert _both(web) == {"web-agent"}


class TestLocate:
    def test_file_that_does_not_exist_yet(self, program):
        zone = locate_zone(program / "mono" / "apps" / "web" / "new" / "a.ts")
        assert zone is not None and zone.path == "apps/web/new/a.ts"

    def test_plain_repo_and_outside(self, program):
        assert locate_zone(program / "plain") is None
        assert locate_zone(program) is None


class TestZoneMap:
    def test_round_trip(self):
        parsed = zc.parse_zone_map(zc.render_zone_map(MONO))
        assert (parsed.owner, parsed.owner_paths, parsed.shared_paths) == (
            MONO.owner,
            MONO.owner_paths,
            MONO.shared_paths,
        )

    @pytest.mark.parametrize("text", ["", "- a", "owner: [", "owner-paths: {}"])
    def test_unusable(self, text):
        with pytest.raises(OwnerPathsError):
            zc.parse_zone_map(text)


class TestPullRequest:
    def test_script_written_file_in_another_zone(self):
        v = zc.evaluate(MONO, "agent/web-agent/build", ["apps/web/a.ts", "apps/api/gen.ts"])
        assert not v.ok
        assert v.refused == {"apps/api/gen.ts": "api-agent"}

    def test_own_and_shared(self):
        v = zc.evaluate(MONO, "agent/web-agent/x", ["apps/web/a.ts", "pnpm-lock.yaml"])
        assert v.ok and v.shared == ["pnpm-lock.yaml"]

    @pytest.mark.parametrize("branch", ["fix/roman/rename", "rename", "dependabot/npm/x"])
    def test_human_crosses_zones(self, branch):
        v = zc.evaluate(MONO, branch, ["apps/web/a", "apps/api/b"])
        assert v.ok and v.agent is None
        assert set(v.zones) == {"web-agent", "api-agent"}

    def test_agent_widens_its_own_zone(self):
        v = zc.evaluate(MONO, "agent/web-agent/x", [zc.ZONE_MAP_PATH])
        assert not v.ok


@pytest.fixture
def pr_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _git(tmp_path, "init", "-b", "main")
    zones = tmp_path / zc.ZONE_MAP_PATH
    zones.parent.mkdir()
    zones.write_text(zc.render_zone_map(MONO), encoding="utf-8")
    (tmp_path / "apps" / "api").mkdir(parents=True)
    (tmp_path / "apps" / "api" / "a.ts").write_text("a")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-m", "base")
    _git(tmp_path, "switch", "-c", "agent/web-agent/x")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _commit(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "work")


def _run(*args: str) -> int:
    return zc.main(["--check", "--base", "main", *args])


class TestCommand:
    def test_own_zone_passes(self, pr_repo):
        (pr_repo / "apps" / "web").mkdir()
        (pr_repo / "apps" / "web" / "ü.ts").write_text("x")
        _commit(pr_repo)
        assert _run() == 0

    def test_moving_a_file_out_of_another_zone(self, pr_repo, capsys):
        (pr_repo / "apps" / "web").mkdir()
        _git(pr_repo, "mv", "apps/api/a.ts", "apps/web/a.ts")
        _commit(pr_repo)
        assert _run() == 3
        assert "apps/api/a.ts  (owner: api-agent)" in capsys.readouterr().err

    def test_the_map_is_read_from_the_base(self, pr_repo):
        taken = RepoConfig(name="r", owner="web-agent", owner_paths={"z/**": "root-agent"})
        (pr_repo / zc.ZONE_MAP_PATH).write_text(zc.render_zone_map(taken), encoding="utf-8")
        _commit(pr_repo)
        assert _run() == 3

    def test_base_without_a_map_uses_the_one_in_the_tree(self, pr_repo):
        _git(pr_repo, "switch", "main")
        _git(pr_repo, "rm", "-q", zc.ZONE_MAP_PATH)
        _git(pr_repo, "commit", "-m", "no map")
        _git(pr_repo, "switch", "-c", "fix/roman/adopt")
        zones = pr_repo / zc.ZONE_MAP_PATH
        zones.parent.mkdir(exist_ok=True)
        zones.write_text(zc.render_zone_map(MONO), encoding="utf-8")
        _commit(pr_repo)
        assert _run() == 0

    @pytest.mark.parametrize(
        "args", [["--map", "nope.yaml"], ["--base", "nope"], ["--map", "nope", "--paths", "a"]]
    )
    def test_cannot_check_is_not_a_pass(self, pr_repo, args):
        assert _run(*args) == 2
