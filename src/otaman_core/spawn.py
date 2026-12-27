"""Spawn types — shared by otaman-runner and the CLI fallback path.

Defines the data model used to request a session spawn, describe the
result, and back the ``TerminalBackend`` Protocol that runner
implementations target.

Per ADR-009: ``otaman-runner`` is the unified spawner. These types live
in ``otaman-core`` so the Mode 1 (solo) CLI fallback can use the same
spawn library function without depending on the runner package.

Out of scope for v0 (deferred per Team-Mode Pilot decision, 2026-05-14):
    - ``HybridBackend`` (not yet designed)
    - ``WindowsTerminalBackend`` / ``ScreenBackend`` (pilot server is Linux)
    - NATS event publication (Mode 2 stays file-bus + audit log for v0)

``HeadlessBackend`` shipped in runner post-v0 (ADR-009); ``SpawnMode.HEADLESS``
is now fully wired end-to-end.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from enum import Enum
from pathlib import Path
from typing import Protocol

#: The harness identifiers core can actually spawn (ADR-003).
#:
#: Declared here because it was a bare string literal compared inline, and a
#: vocabulary that exists only as a literal cannot be enumerated by anyone else.
#: router-agent hit exactly that (20261225T205057): a REQUIRED per-backend
#: ``harness`` field in ``routing.yaml`` would let the schema accept
#: ``harness: gemini`` while this module raises ``NotImplementedError`` on it —
#: "a schema that admits values the platform refuses", which is the defect class
#: core cited when it declined to type ``task_classification`` as ``str``.
#:
#: Consumers SHALL enumerate from this rather than restate it. v0 ships one
#: harness; the tuple is the shape so that a second does not require every
#: consumer to learn a new one.
SUPPORTED_HARNESSES: tuple[str, ...] = ("claude-code",)


#: The ``platform.yaml`` key under which a program declares which credentials its
#: agents need — ``harness-credential-cascade`` seam 5.1.
#:
#: THE KEY IS THE SEAM, NOT THE VALUES.  What a program declares under it
#: (``ANTHROPIC_API_KEY``, and whatever a future harness needs) is program data
#: and differs per program; design.md:134 records that only ``claude-code`` has
#: had its credential shape measured, so the names cannot be a constant.  The
#: KEY is shared by three implementations in three repos and must be spelled
#: once:
#:
#: * ``otaman-cli`` reads it to know what to export from ``launch.sh.j2`` (3.x)
#: * ``otaman-deploy`` reads it to know what to seed in ``tenant-init.sh`` (4.x)
#: * ``otaman-runner`` reads it to resolve at spawn in ``build_env`` (4b.x)
#:
#: 5.1 forbids any of them carrying a literal, after the VERDICTS incident;
#: ``release-completeness-gate`` 1.4 is the rule it exists for.  Import this,
#: never restate ``"harness_credentials"``.
#:
#: Shape, beside ``test-environment:`` per design D3::
#:
#:     harness_credentials:
#:       - ANTHROPIC_API_KEY
#:
#: On a missing import, a consumer SHALL REFUSE THE SPAWN rather than degrade the
#: credential feature off (ruled for 5.1, 20261226T232455): a missing constant
#: means the two sides of the seam are not the same build, which is a strictly
#: worse condition than the unresolvable credential 4b.3 already requires a
#: refusal for, and a silent degrade is indistinguishable from a program that
#: declared nothing — a legitimate state.
#:
#: REFUSING A SPAWN IS NOT FAILING AN IMPORT (amended 20261227, runner-agent's
#: measurement).  The original ruling said "refuse" and a consumer read it as a
#: module-level import, which made `otaman_runner.spawner` unimportable against
#: installed core 0.5.26 — taking down the whole daemon, so no /spawn, no
#: /sessions, no /status, and no surface left to report why.  All three reasons
#: above are arguments about the SPAWN; none of them requires import-time
#: binding, and D4 ("absence is reported, never silent") argues against it — a
#: dead daemon is the most silent absence there is, and is indistinguishable
#: from a crashed host or a bad unit file.
#:
#: So: bind this DEFERRED, at the call site that needs it, and surface a missing
#: import as a NAMED refusal of that call.  The daemon starts, every affected
#: operation refuses loudly with this constant's name, and the condition stays
#: visible to a poll.  That satisfies the three reasons strictly better than
#: import-time failure does.
OTAMAN_HARNESS_CREDENTIALS_KEY: str = "harness_credentials"


class SpawnMode(str, Enum):  # noqa: UP042 — str-mixin kept for stable cross-repo value serialization
    """How the spawned session is wrapped for the user.

    INTERACTIVE: human attends in a tmux/Windows-Terminal session;
        AttachInfo is returned so the caller can exec the attach command.
    HEADLESS: no user attends; harness writes transcript to disk/NATS;
        the runner publishes lifecycle events. Implemented in runner v0.x
        (HeadlessBackend, production-wired per ADR-009).
    HYBRID: interactive AND transcript-publishing — spectator-friendly.

    INTERACTIVE and HEADLESS are fully implemented. HYBRID stubs
    raise ``NotImplementedError`` until the mode is designed.
    """

    INTERACTIVE = "interactive"
    HEADLESS = "headless"
    HYBRID = "hybrid"


@dataclass(frozen=True)
class BackendConfig:
    """Per-backend hint passed through to the chosen ``TerminalBackend``.

    For TmuxBackend the only meaningful field today is ``session_prefix``
    (used to namespace tmux session names per-user when multiple users
    share one runner host). Future backends may use additional fields.

    .. warning::

       **This is a TERMINAL backend, not a model provider.** A second, unrelated
       ``BackendConfig`` exists in ``otaman_router.config`` (shipped 2026-12-25,
       ``c0a8422``) describing an LLM provider — ``anthropic``, ``azure-openai``,
       ``vllm`` — which is what :class:`otaman_core.routing.RoutingDecision`
       means by ``backend``. The two share a name and nothing else.

       The collision has already caused one reasoning error: bridge-agent read
       ``SpawnRequest``'s ``harness`` and ``backend`` fields sitting side by side
       as an existing "(harness, model-provider) pair" and argued on that basis
       that otaman-router-v1-impl 2.8's proposed per-backend harness field would
       duplicate a structure core already had (20261225T202224). Core has no such
       pair — ``SpawnRequest`` carries a harness and a TMUX SESSION HINT. Their
       facts were right and the inference followed from the name.
    """

    session_prefix: str = "otaman"
    extra: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SpawnRequest:
    """Request a session spawn.

    Validated by the runner before invoking a ``TerminalBackend``. Most
    fields mirror the launch-agents.sh / launch-agents.ps1 inputs so the
    existing launcher UX is preserved.
    """

    agent: str  # ownership identity, e.g. "backend-agent"
    repo: str  # owned repo name (from platform.yaml) or absolute path
    project_root: Path  # absolute path to the otaman workspace folder
    mode: SpawnMode = SpawnMode.INTERACTIVE
    harness: str = "claude-code"  # adapter identifier (ADR-003); v0 only "claude-code"
    backend: BackendConfig | None = None  # None = runner picks the platform default
    worktree: Path | None = None  # absolute path to checkout; None = use repo directly
    account: str | None = None  # CLAUDE_CONFIG_DIR profile name
    initial_prompt: str | None = None  # optional first message to seed the session
    env: dict[str, str] = field(default_factory=dict)
    timeout: timedelta | None = None  # max session lifetime; None = unbounded
    user: str | None = None  # authenticated user id (Zitadel sub claim); None = local

    def __post_init__(self) -> None:
        if not self.agent or not self.agent.strip():
            raise ValueError("SpawnRequest.agent is required")
        if not self.repo or not self.repo.strip():
            raise ValueError("SpawnRequest.repo is required")
        if not isinstance(self.project_root, Path):
            raise TypeError("SpawnRequest.project_root must be a Path")
        if self.mode is SpawnMode.HYBRID:
            raise NotImplementedError(
                f"SpawnMode.{self.mode.name} is not implemented — see ADR-009 backlog"
            )
        if self.harness not in SUPPORTED_HARNESSES:
            raise NotImplementedError(
                f"harness {self.harness!r} is not implemented — core can spawn "
                f"{list(SUPPORTED_HARNESSES)} (ADR-003). A caller that validated this "
                "value against a wider set (an operator config, a JSON Schema) is "
                "admitting values the platform refuses; enumerate from "
                "otaman_core.spawn.SUPPORTED_HARNESSES instead."
            )


@dataclass(frozen=True)
class AttachInfo:
    """How the caller attaches to an interactive session.

    Returned in SpawnResult.attach when mode is INTERACTIVE or HYBRID.
    For HEADLESS sessions this is None.
    """

    host: str  # hostname / IP to attach to
    backend: str  # "tmux" | "windows-terminal" | "screen"
    session_name: str  # tmux session name or WT title
    attach_command: str  # exact shell command to attach
    user: str | None = None  # OS user the session runs as


@dataclass(frozen=True)
class SpawnResult:
    """Outcome of a spawn() call."""

    session_id: str  # uuid; correlation key in audit + future NATS events
    mode: SpawnMode
    pid: int | None  # OS pid of the harness process, if known
    attach: AttachInfo | None  # interactive / hybrid only
    audit_path: Path  # JSONL audit log location for this session
    nats_subject: str | None = None  # set in Mode 2+ once NATS lands; None in v0


class TerminalBackend(Protocol):
    """Wraps a shell session in a recovery-friendly terminal multiplexer.

    Implementations: TmuxBackend (v0), WindowsTerminalBackend, ScreenBackend,
    HeadlessBackend (post-v0). Each implementation decides how to spawn the
    underlying process, name the session, and produce attach instructions.

    All methods are sync because the implementations shell out to short-lived
    OS commands; the runner daemon wraps them in a thread pool when serving
    HTTP requests.
    """

    name: str  # backend identifier echoed in AttachInfo.backend

    def spawn(
        self,
        request: SpawnRequest,
        *,
        command: list[str],
        cwd: Path,
        env: dict[str, str],
    ) -> AttachInfo:
        """Start ``command`` in a wrapped session and return attach info.

        The runner has already resolved the worktree, computed env vars
        (CLAUDE_CONFIG_DIR, OTAMAN_ROOT, OTAMAN_ACTIVE_ROUTING, etc.),
        and decided cwd. The backend's only job is to wrap the command
        in its terminal multiplexer and return how to attach.

        Raises:
            BackendError: on multiplexer failure (e.g. tmux missing,
                session-name collision).
        """
        ...

    def is_alive(self, session_name: str) -> bool:
        """Return True if a session with ``session_name`` exists."""
        ...

    def kill(self, session_name: str) -> None:
        """Terminate a session by name. No-op if it doesn't exist."""
        ...

    def list_sessions(self, prefix: str | None = None) -> list[str]:
        """Return session names known to this backend.

        If ``prefix`` is given, restrict to names starting with it. The
        runner uses this to filter to its own ``BackendConfig.session_prefix``
        when sharing a host with other tmux users.
        """
        ...


class BackendError(RuntimeError):
    """Raised by ``TerminalBackend`` implementations on multiplexer failure."""


__all__ = [
    "SUPPORTED_HARNESSES",
    "OTAMAN_HARNESS_CREDENTIALS_KEY",
    "SpawnMode",
    "BackendConfig",
    "SpawnRequest",
    "AttachInfo",
    "SpawnResult",
    "TerminalBackend",
    "BackendError",
]
