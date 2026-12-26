"""Tests for otaman_core.spawn — shared spawn types."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from otaman_core.spawn import (
    OTAMAN_HARNESS_CREDENTIALS_KEY,
    SUPPORTED_HARNESSES,
    AttachInfo,
    BackendConfig,
    BackendError,
    SpawnMode,
    SpawnRequest,
    SpawnResult,
    TerminalBackend,
)


class TestSpawnMode:
    def test_string_values(self):
        assert SpawnMode.INTERACTIVE.value == "interactive"
        assert SpawnMode.HEADLESS.value == "headless"
        assert SpawnMode.HYBRID.value == "hybrid"

    def test_round_trip_through_string(self):
        assert SpawnMode("interactive") is SpawnMode.INTERACTIVE


class TestBackendConfig:
    def test_defaults(self):
        cfg = BackendConfig()
        assert cfg.session_prefix == "otaman"
        assert cfg.extra == {}

    def test_custom_prefix(self):
        cfg = BackendConfig(session_prefix="greenbin")
        assert cfg.session_prefix == "greenbin"


class TestSpawnRequest:
    def _valid_kwargs(self, tmp_path: Path) -> dict:
        return {
            "agent": "backend-agent",
            "repo": "auth-service",
            "project_root": tmp_path,
        }

    def test_minimal_valid_request(self, tmp_path):
        req = SpawnRequest(**self._valid_kwargs(tmp_path))
        assert req.agent == "backend-agent"
        assert req.mode is SpawnMode.INTERACTIVE
        assert req.harness == "claude-code"
        assert req.backend is None
        assert req.env == {}

    def test_empty_agent_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="agent is required"):
            SpawnRequest(agent="", repo="auth-service", project_root=tmp_path)

    def test_whitespace_agent_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="agent is required"):
            SpawnRequest(agent="   ", repo="auth-service", project_root=tmp_path)

    def test_empty_repo_rejected(self, tmp_path):
        with pytest.raises(ValueError, match="repo is required"):
            SpawnRequest(agent="backend-agent", repo="", project_root=tmp_path)

    def test_project_root_must_be_path(self):
        with pytest.raises(TypeError, match="project_root must be a Path"):
            SpawnRequest(
                agent="backend-agent",
                repo="auth-service",
                project_root="/tmp/wrong-type",  # type: ignore[arg-type]
            )

    def test_headless_mode_is_accepted(self, tmp_path):
        # SpawnMode.HEADLESS guard lifted — HeadlessBackend is production-wired
        # in otaman-runner (ADR-009). SpawnRequest construction must not raise.
        req = SpawnRequest(
            agent="backend-agent",
            repo="auth-service",
            project_root=tmp_path,
            mode=SpawnMode.HEADLESS,
        )
        assert req.mode is SpawnMode.HEADLESS

    def test_hybrid_mode_not_implemented(self, tmp_path):
        with pytest.raises(NotImplementedError, match="HYBRID"):
            SpawnRequest(
                agent="backend-agent",
                repo="auth-service",
                project_root=tmp_path,
                mode=SpawnMode.HYBRID,
            )

    def test_non_claude_code_harness_not_implemented(self, tmp_path):
        with pytest.raises(NotImplementedError, match="openai-agents"):
            SpawnRequest(
                agent="backend-agent",
                repo="auth-service",
                project_root=tmp_path,
                harness="openai-agents",
            )

    def test_optional_fields_persist(self, tmp_path):
        worktree = tmp_path / "worktree"
        req = SpawnRequest(
            agent="backend-agent",
            repo="auth-service",
            project_root=tmp_path,
            worktree=worktree,
            account="greenbin",
            initial_prompt="implement OAuth",
            env={"FOO": "bar"},
            timeout=timedelta(hours=2),
            user="zitadel-user-id-123",
        )
        assert req.worktree == worktree
        assert req.account == "greenbin"
        assert req.initial_prompt == "implement OAuth"
        assert req.env == {"FOO": "bar"}
        assert req.timeout == timedelta(hours=2)
        assert req.user == "zitadel-user-id-123"

    def test_request_is_hashable(self, tmp_path):
        """frozen=True dataclass should be hashable for set/dict membership."""
        req = SpawnRequest(agent="a", repo="r", project_root=tmp_path)
        with pytest.raises(TypeError):
            # env is a dict, so direct hashing of the request fails;
            # this is intentional — env is mutable in spirit. Test that
            # immutable-only construction works:
            hash(req)
        # But constructing identical requests doesn't crash
        req2 = SpawnRequest(agent="a", repo="r", project_root=tmp_path)
        assert req == req2


class TestAttachInfo:
    def test_minimal(self):
        info = AttachInfo(
            host="localhost",
            backend="tmux",
            session_name="otaman-backend-agent-auth-service",
            attach_command="tmux attach -t otaman-backend-agent-auth-service",
        )
        assert info.user is None  # defaults to local

    def test_with_user(self):
        info = AttachInfo(
            host="100.65.57.73",
            backend="tmux",
            session_name="otaman-alice-auth-service",
            attach_command="ssh romans@100.65.57.73 -t tmux attach -t otaman-alice-auth-service",
            user="alice",
        )
        assert info.user == "alice"


class TestSpawnResult:
    def test_interactive_result(self, tmp_path):
        attach = AttachInfo(
            host="localhost",
            backend="tmux",
            session_name="test-session",
            attach_command="tmux attach -t test-session",
        )
        result = SpawnResult(
            session_id="abc-123",
            mode=SpawnMode.INTERACTIVE,
            pid=12345,
            attach=attach,
            audit_path=tmp_path / "audit.jsonl",
        )
        assert result.nats_subject is None  # v0


class TestTerminalBackendProtocol:
    """Verify Protocol shape — duck-typed conformance check."""

    def test_minimal_implementation_satisfies_protocol(self):
        class StubBackend:
            name = "stub"

            def spawn(self, request, *, command, cwd, env):
                return AttachInfo(
                    host="localhost",
                    backend="stub",
                    session_name="stub-session",
                    attach_command="echo attached",
                )

            def is_alive(self, session_name):
                return False

            def kill(self, session_name):
                pass

            def list_sessions(self, prefix=None):
                return []

        stub: TerminalBackend = StubBackend()
        assert stub.name == "stub"


class TestBackendError:
    def test_is_runtime_error(self):
        assert issubclass(BackendError, RuntimeError)

    def test_raisable(self):
        with pytest.raises(BackendError, match="tmux not found"):
            raise BackendError("tmux not found on PATH")


class TestBackendConfigNamesItsCollision:
    """Two unrelated `BackendConfig` classes exist in this fleet.

    Core's (here) is a TerminalBackend hint; otaman_router.config's describes an
    LLM provider. They share a name and nothing else, and the collision has
    already produced one reasoning error: bridge-agent read SpawnRequest's
    `harness` + `backend` as an existing "(harness, model-provider) pair"
    (20261225T202224). Their facts were right; the inference followed from the
    name. The disclaimer is the fix, so it is held in place.
    """

    def test_the_docstring_disambiguates_it_from_the_router_type(self) -> None:
        doc = BackendConfig.__doc__ or ""
        assert "TERMINAL backend, not a model provider" in doc
        assert "otaman_router.config" in doc

    def test_the_fields_are_terminal_concerns_not_provider_concerns(self) -> None:
        """Behavioural check behind the prose: no provider field ever appears here.

        If one is added, the disclaimer stops being true and this fails rather
        than letting the two types quietly converge.
        """
        fields = set(BackendConfig.__dataclass_fields__)
        assert fields == {"session_prefix", "extra"}, (
            f"spawn.BackendConfig gained a field: {fields}. If it is a provider "
            "concern, the docstring's disclaimer is now wrong; if it is a terminal "
            "concern, widen this assertion deliberately."
        )


class TestSupportedHarnessesIsDeclaredNotLiteral:
    """The legal harness set must be enumerable by consumers, not inlined here.

    router-agent (20261225T205057): a REQUIRED per-backend `harness` field in
    routing.yaml would let their schema accept `harness: gemini` while this
    module raises on it — "a schema that admits values the platform refuses",
    the defect class core cited when it declined to type task_classification as
    `str`. A vocabulary that exists only as a string literal cannot be
    enumerated by anyone, which is why it is now a constant.
    """

    def test_the_vocabulary_is_exported(self) -> None:
        from otaman_core import spawn

        assert "SUPPORTED_HARNESSES" in spawn.__all__
        assert spawn.SUPPORTED_HARNESSES == ("claude-code",)

    def test_the_default_harness_is_in_the_supported_set(self) -> None:
        """A default outside the set would make the zero-arg construction raise."""
        default = SpawnRequest.__dataclass_fields__["harness"].default
        assert default in SUPPORTED_HARNESSES

    def test_an_unsupported_harness_is_refused_and_names_the_set(self) -> None:
        with pytest.raises(NotImplementedError) as exc:
            SpawnRequest(agent="a", repo="r", project_root=Path("/tmp"), harness="gemini")
        msg = str(exc.value)
        assert "gemini" in msg
        assert "claude-code" in msg, "the error must name what IS supported"
        assert "SUPPORTED_HARNESSES" in msg, "and where to enumerate it from"

    def test_the_comparison_is_membership_so_a_second_harness_needs_no_code_change(
        self,
    ) -> None:
        """Guard the shape: `!= "claude-code"` would pass every test above.

        Monkeypatching the tuple must change what is accepted. If the check were
        still an equality against a literal, it would not.
        """
        import otaman_core.spawn as spawn_mod

        original = spawn_mod.SUPPORTED_HARNESSES
        try:
            spawn_mod.SUPPORTED_HARNESSES = ("claude-code", "gemini")
            req = SpawnRequest(agent="a", repo="r", project_root=Path("/tmp"), harness="gemini")
            assert req.harness == "gemini"
        finally:
            spawn_mod.SUPPORTED_HARNESSES = original


class TestHarnessCredentialsKeyIsTheSeam:
    """`harness-credential-cascade` 5.1 — one key, three repos, no literals.

    cli exports from it, deploy seeds from it, runner resolves from it. 5.1
    forbids any side carrying a literal after the VERDICTS incident, so the
    value and the export are both pinned here: a consumer that imports this
    cannot drift from a consumer that imports this, and the only way to drift
    is to stop importing it.
    """

    def test_the_key_is_the_declared_value(self) -> None:
        assert OTAMAN_HARNESS_CREDENTIALS_KEY == "harness_credentials"

    def test_it_is_exported_so_three_repos_can_import_it(self) -> None:
        from otaman_core import spawn

        assert "OTAMAN_HARNESS_CREDENTIALS_KEY" in spawn.__all__, (
            "three repos import this across a seam; dropping it from __all__ "
            "makes the import a private-name access that linters will strip"
        )

    def test_it_is_a_plain_str_not_an_enum_or_path(self) -> None:
        """Consumers index a parsed mapping with it; a str-mixin enum would key differently."""
        assert type(OTAMAN_HARNESS_CREDENTIALS_KEY) is str

    def test_it_lives_beside_the_harness_vocabulary_it_belongs_to(self) -> None:
        """Placement is the contract: design.md points at spawn.py for harness vocabulary."""
        from otaman_core import spawn

        assert hasattr(spawn, "SUPPORTED_HARNESSES")
