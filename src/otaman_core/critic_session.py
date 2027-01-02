"""May a critic session start now, and the one record of the sessions that did.

spec-proposal-constitutional-gate 1.5. The runner, plugin and cli all need the same
answer and the same count, so both live here. The settings are
``hooks.spec-proposal-critique.session`` in the program's
``verification-gates.yaml``; the record is
``<otaman-folder>/.agents/usage/critic-cost.jsonl``, one line per session. This
module is the only writer of that file.

A request that revises another is the same proposal
(:mod:`otaman_core.proposal_chain`): passes and ``max-sessions`` are counted, and
lines are recorded, under the FIRST request's stem, whichever stem the caller passes.

The life of one session:

1. :func:`reserve_session` — asks, and in the same locked step writes the line, so
   two starts cannot both take the last place;
2. :func:`finish_session` — the session ran: completes that line;
3. :func:`release_session` — the session never ran: removes it, so it uses no pass
   and does not count.

A line left without an outcome (a caller that died) still counts: nobody knows that
its session did not run.

A requirement session (``kind="requirement"``) is counted per change instead: one
session a pass, at most ``max-passes`` over all its texts, none for a text already
read. See :func:`reserve_session`.

Every doubt means no: a file that is absent or unreadable, a value that is not what
it must be, a record that cannot be read, a lock that cannot be taken.
"""

from __future__ import annotations

import json
import os
import sys
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from otaman_core.change_documents import (
    change_sensitivity,
    documents_digest,
    request_stems,
    requirement_documents,
)
from otaman_core.proposal_chain import RevisionError, request_chain, revision_chain
from otaman_core.sensitivity import SensitivityError
from otaman_core.spec_gate import CriticCost, record_critic_cost
from otaman_core.spec_lifecycle import is_research, openspec_is_unreadable, read_openspec
from otaman_core.verification_gates import (
    KIND_HOOKS,
    KIND_PROPOSAL,
    KIND_REQUIREMENT,
    SessionSettings,
    default_session_settings,
    parse_verification_gates,
)

if sys.platform == "win32":  # pragma: no cover - not reached on POSIX
    import msvcrt

    def _try_lock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)

else:
    import fcntl

    def _try_lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


GATES_FILE = "verification-gates.yaml"
COST_RECORD = Path(".agents") / "usage" / "critic-cost.jsonl"

#: :attr:`SessionDecision.code` values.
ALLOWED = "allowed"
OFF = "off"  # not turned on
BAD_SETTING = "bad-setting"  # unreadable file or wrong value: say so
PASS_LIMIT = "pass-limit"
SESSION_LIMIT = "session-limit"
ALREADY_STARTED = "already-started"  # this critic had this pass; no retry
NO_RECORD = "no-record"  # the count cannot be read or written
BAD_REFERENCE = "bad-reference"  # the request or what it revises cannot be followed
# requirement sessions only
NOT_AUTHORED = "not-authored"  # not at stage authored, or research
NOT_ELIGIBLE = "not-eligible"  # this critic may not read it, or nobody can tell
NO_DOCUMENTS = "no-documents"  # nothing to read, or a document cannot be read
SAME_TEXT = "same-text"  # these documents already had a session

_LOCK_SECONDS = 10.0


class CriticRecordError(ValueError):
    """The cost record cannot be read, locked or written as asked."""


@dataclass(frozen=True)
class SessionDecision:
    """``allowed``, and if not, ``code`` and a ``reason`` fit to show a person."""

    allowed: bool
    code: str
    reason: str
    model: str | None = None
    #: From :func:`reserve_session` when allowed: hand it to finish or release.
    reservation: str | None = None
    #: The first request's stem, or the change, which the session counts under.
    proposal: str | None = None
    #: The level of mistake to ask the critic for.
    level: int | None = None
    pass_index: int | None = None
    #: A requirement session: the digest to write in the result's ``text``.
    text: str | None = None


def _unique_key_loader() -> Any:
    import yaml

    class Loader(yaml.SafeLoader):
        pass

    def _mapping(loader: Any, node: Any) -> dict[Any, Any]:
        keys = [
            (key.tag, key.value)
            for key, _ in node.value
            if isinstance(key, yaml.ScalarNode) and key.tag != "tag:yaml.org,2002:merge"
        ]
        if len(keys) != len(set(keys)):
            raise yaml.YAMLError(f"a key is written twice at line {node.start_mark.line + 1}")
        return dict(loader.construct_mapping(node, deep=True))

    Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)
    return Loader


def load_session_settings(root: Path, *, kind: str = KIND_PROPOSAL) -> SessionSettings:
    """The program's settings for *kind*. Off when absent; off and named when unreadable."""
    import yaml

    path = Path(root) / GATES_FILE
    try:
        text = path.read_text(encoding="utf-8")
        config = parse_verification_gates(yaml.load(text, Loader=_unique_key_loader()))
    except FileNotFoundError:
        return default_session_settings(kind)
    except Exception as exc:  # noqa: BLE001 - whatever fails, the answer is off
        return default_session_settings(kind, (f"{GATES_FILE} cannot be read or parsed: {exc}",))
    if kind == KIND_REQUIREMENT and config.requirement_problem:
        return default_session_settings(kind, (config.requirement_problem,))
    hook = config.hooks.get(KIND_HOOKS[kind])
    if hook is None or hook.session is None:
        return default_session_settings(kind)
    return hook.session


# -- the record ---------------------------------------------------------------


@contextmanager
def _locked(root: Path) -> Iterator[None]:
    lock = (Path(root) / COST_RECORD).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a+b") as handle:
        deadline = time.monotonic() + _LOCK_SECONDS
        while True:
            try:
                _try_lock(handle.fileno())
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise CriticRecordError(f"{lock} stayed locked") from exc
                time.sleep(0.02)
        try:
            yield
        finally:
            _unlock(handle.fileno())


def _read(root: Path) -> list[dict[str, Any]]:
    path = Path(root) / COST_RECORD
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, UnicodeError) as exc:
        raise CriticRecordError(f"{path} cannot be read: {exc}") from exc
    lines: list[dict[str, Any]] = []
    for number, raw in enumerate(text.split("\n"), 1):
        if not raw.strip():
            continue
        try:
            line = json.loads(raw)
        except ValueError:
            line = None
        if not (isinstance(line, dict) and isinstance(line.get("change"), str)):
            # it could be a session of any proposal, so no count is safe
            raise CriticRecordError(f"{path} line {number} is not a cost line")
        lines.append(line)
    return lines


def _write(root: Path, lines: list[dict[str, Any]]) -> None:
    path = Path(root) / COST_RECORD
    temporary = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    try:
        for attempt in range(50):
            try:
                os.replace(temporary, path)
                return
            except PermissionError:  # pragma: no cover - Windows, a reader holds it
                if attempt == 49:
                    raise
                time.sleep(0.02)
    finally:
        temporary.unlink(missing_ok=True)


def _line(cost: CriticCost, reservation: str) -> dict[str, Any]:
    return {
        "id": reservation,
        "change": cost.change,
        "critic": cost.critic,
        "pass": cost.pass_index,
        "model": cost.model,
        "route": cost.route,
        "input_tokens": cost.input_tokens,
        "output_tokens": cost.output_tokens,
        "usd": cost.usd,
        "at": cost.at,
        "outcome": cost.outcome,
        "session": cost.session,
        "kind": cost.kind,
        "level": cost.level,
        "text": cost.text,
    }


def _cost(line: Mapping[str, Any]) -> CriticCost:
    return CriticCost(
        change=line["change"],
        critic=line.get("critic", ""),
        pass_index=line.get("pass", 0),
        input_tokens=line.get("input_tokens"),
        output_tokens=line.get("output_tokens"),
        usd=line.get("usd"),
        at=line.get("at", ""),
        route=line.get("route"),
        model=line.get("model"),
        outcome=line.get("outcome"),
        session=line.get("session"),
        kind=line.get("kind") or KIND_PROPOSAL,
        level=line.get("level"),
        text=line.get("text"),
    )


def read_critic_costs(root: Path) -> list[CriticCost]:
    """Every recorded session. Raises :class:`CriticRecordError` if unreadable."""
    return [_cost(line) for line in _read(root)]


# -- the question -------------------------------------------------------------


def _decide(
    settings: SessionSettings,
    lines: list[dict[str, Any]],
    chain: list[str],
    critic: str,
    pass_index: int | None,
) -> SessionDecision:
    def no(code: str, reason: str) -> SessionDecision:
        return SessionDecision(False, code, reason, proposal=chain[-1])

    if type(pass_index) is not int or not 1 <= pass_index <= settings.max_passes:
        return no(PASS_LIMIT, f"pass {pass_index} is not allowed: max-passes {settings.max_passes}")
    mine = [
        line
        for line in lines
        if line["change"] in chain and (line.get("kind") or KIND_PROPOSAL) == KIND_PROPOSAL
    ]
    if any(line.get("critic") == critic and line.get("pass") == pass_index for line in mine):
        return no(ALREADY_STARTED, f"{critic} already had a session for pass {pass_index}")
    if settings.max_sessions and len(mine) >= settings.max_sessions:
        return no(
            SESSION_LIMIT,
            f"the limit of {settings.max_sessions} sessions per proposal (max-sessions) is reached",
        )
    return SessionDecision(
        True,
        ALLOWED,
        "",
        model=settings.model,
        proposal=chain[-1],
        level=settings.level,
        pass_index=pass_index,
    )


@dataclass(frozen=True)
class _Change:
    name: str
    text: str


def _change(root: Path, change_dir: Path | None, critic: str) -> _Change | SessionDecision:
    """What must be true of the change itself before anyone is asked to read it."""

    def no(code: str, reason: str) -> SessionDecision:
        return SessionDecision(False, code, reason)

    if change_dir is None:
        return no(NO_DOCUMENTS, "a requirement session needs change_dir")
    change_dir = Path(change_dir)
    path = change_dir / ".openspec.yaml"
    if not path.is_file() or openspec_is_unreadable(path):
        return no(NOT_AUTHORED, f"{path} is absent or cannot be read")
    openspec = read_openspec(path)
    if is_research(openspec) or openspec.get("stage") != "authored":
        return no(NOT_AUTHORED, f"{change_dir.name} is not a change at stage authored")
    owner = str(openspec.get("spec_owner") or "").strip()
    if critic == owner:
        return no(NOT_ELIGIBLE, f"{critic} is the change's spec owner")
    try:
        sensitivity = change_sensitivity(root, openspec)
        for stem in request_stems(openspec):
            if any(str(front.get("from")) == critic for _, front in revision_chain(root, stem)):
                return no(NOT_ELIGIBLE, f"{critic} proposed this change")
    except (SensitivityError, RevisionError) as exc:
        return no(NOT_ELIGIBLE, str(exc))
    if sensitivity is not None:
        import yaml

        try:
            gates = yaml.safe_load((Path(root) / GATES_FILE).read_text(encoding="utf-8"))
            cleared = parse_verification_gates(gates).cleared_for(sensitivity)
        except Exception as exc:  # noqa: BLE001 - clearance unknown means not cleared
            return no(NOT_ELIGIBLE, f"clearance for {sensitivity!r} cannot be read: {exc}")
        if critic not in cleared:
            return no(NOT_ELIGIBLE, f"{critic} is not cleared for {sensitivity!r}")
    try:
        documents = requirement_documents(change_dir)
    except (OSError, UnicodeError) as exc:
        return no(NO_DOCUMENTS, f"a document of {change_dir.name} cannot be read: {exc}")
    if not documents:
        return no(NO_DOCUMENTS, f"{change_dir.name} has no documents to read")
    return _Change(change_dir.name, documents_digest(documents))


def _decide_requirement(
    settings: SessionSettings,
    lines: list[dict[str, Any]],
    change: _Change,
    pass_index: int | None,
) -> SessionDecision:
    def no(code: str, reason: str) -> SessionDecision:
        return SessionDecision(False, code, reason, proposal=change.name)

    mine = [
        line
        for line in lines
        if line["change"] == change.name and line.get("kind") == KIND_REQUIREMENT
    ]
    if any(line.get("text") == change.text for line in mine):
        return no(SAME_TEXT, f"{change.name} already had a session for this text")
    if len(mine) >= settings.max_passes:
        return no(
            SESSION_LIMIT,
            f"the limit of {settings.max_passes} sessions per change (max-passes) is reached",
        )
    used = {line.get("pass") for line in mine}
    if pass_index is None:
        pass_index = next(n for n in range(1, settings.max_passes + 2) if n not in used)
    if type(pass_index) is not int or not 1 <= pass_index <= settings.max_passes:
        return no(PASS_LIMIT, f"pass {pass_index} is not allowed: max-passes {settings.max_passes}")
    if pass_index in used:
        return no(ALREADY_STARTED, f"{change.name} already had pass {pass_index}")
    return SessionDecision(
        True,
        ALLOWED,
        "",
        model=settings.model,
        proposal=change.name,
        level=settings.level,
        pass_index=pass_index,
        text=change.text,
    )


def _prepare(
    root: Path, subject: str, critic: str, kind: str, change_dir: Path | None
) -> tuple[SessionSettings, list[str] | _Change] | SessionDecision:
    settings = load_session_settings(root, kind=kind)
    if refusal := _switched_off(settings):
        return refusal
    if kind == KIND_PROPOSAL:
        chain = _chain(root, subject)
        return chain if isinstance(chain, SessionDecision) else (settings, chain)
    change = _change(root, change_dir, critic)
    if isinstance(change, SessionDecision):
        return change
    if change.name != subject:
        return SessionDecision(
            False, NO_DOCUMENTS, f"{subject!r} is not the change in {change_dir}"
        )
    return settings, change


def _answer(
    settings: SessionSettings,
    lines: list[dict[str, Any]],
    found: list[str] | _Change,
    critic: str,
    pass_index: int | None,
) -> SessionDecision:
    if isinstance(found, _Change):
        return _decide_requirement(settings, lines, found, pass_index)
    return _decide(settings, lines, found, critic, pass_index)


def _chain(root: Path, proposal: str) -> list[str] | SessionDecision:
    try:
        return request_chain(root, proposal)
    except RevisionError as exc:
        return SessionDecision(False, BAD_REFERENCE, str(exc))


def _switched_off(settings: SessionSettings) -> SessionDecision | None:
    if settings.problems:
        return SessionDecision(False, BAD_SETTING, "; ".join(settings.problems))
    if not settings.on:
        what = "critic" if settings.kind == KIND_PROPOSAL else "requirement critique"
        return SessionDecision(False, OFF, f"{what} sessions are not turned on for this program")
    return None


def may_start_session(
    root: Path,
    proposal: str,
    *,
    critic: str,
    pass_index: int | None = None,
    kind: str = KIND_PROPOSAL,
    change_dir: Path | None = None,
) -> SessionDecision:
    """May a session start now? Reserves nothing: for showing, not for starting.

    *root* is the otaman folder; *proposal* what :func:`reserve_session` takes.
    """
    ready = _prepare(root, proposal, critic, kind, change_dir)
    if isinstance(ready, SessionDecision):
        return ready
    settings, found = ready
    try:
        if not (Path(root) / COST_RECORD).parent.is_dir():
            return _answer(settings, [], found, critic, pass_index)
        with _locked(root):
            return _answer(settings, _read(root), found, critic, pass_index)
    except (CriticRecordError, OSError) as exc:
        return SessionDecision(False, NO_RECORD, str(exc))


def reserve_session(
    root: Path,
    proposal: str,
    *,
    critic: str,
    pass_index: int | None = None,
    route: str | None = None,
    kind: str = KIND_PROPOSAL,
    change_dir: Path | None = None,
) -> SessionDecision:
    """:func:`may_start_session`, and if allowed take the place in the same step.

    For a proposal, *proposal* is the message stem of the spec-change-request and
    *pass_index* is required. For ``kind="requirement"``, *proposal* is the change
    name, *change_dir* its folder, and *pass_index* may be left to core.
    """
    ready = _prepare(root, proposal, critic, kind, change_dir)
    if isinstance(ready, SessionDecision):
        return ready
    settings, found = ready
    try:
        with _locked(root):
            lines = _read(root)
            decision = _answer(settings, lines, found, critic, pass_index)
            if not decision.allowed:
                return decision
            reservation = uuid.uuid4().hex
            cost = record_critic_cost(
                str(decision.proposal),
                critic=critic,
                pass_index=int(decision.pass_index or 0),
                input_tokens=None,
                output_tokens=None,
                usd=None,
                at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                route=route,
                model=settings.model,
                kind=settings.kind,
                level=settings.level,
                text=decision.text,
            )
            _write(root, [*lines, _line(cost, reservation)])
    except (CriticRecordError, OSError) as exc:
        return SessionDecision(False, NO_RECORD, str(exc))
    return replace(decision, reservation=reservation)


def _open_line(lines: list[dict[str, Any]], reservation: str) -> int:
    for index, line in enumerate(lines):
        if line.get("id") == reservation:
            if line.get("outcome") is not None:
                raise CriticRecordError(f"session {reservation} already has an outcome")
            return index
    raise CriticRecordError(f"no reserved session {reservation}")


def finish_session(
    root: Path,
    reservation: str,
    *,
    outcome: str,
    session: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    usd: float | None = None,
) -> CriticCost:
    """Record how a session that ran ended. Leave out numbers nobody reported."""
    if outcome is None:
        raise ValueError("a finished session needs an outcome")
    with _locked(root):
        lines = _read(root)
        index = _open_line(lines, reservation)
        old = _cost(lines[index])
        cost = record_critic_cost(
            old.change,
            critic=old.critic,
            pass_index=old.pass_index,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            usd=usd,
            at=old.at,
            route=old.route,
            model=old.model,
            outcome=outcome,
            session=session,
            kind=old.kind,
            level=old.level,
            text=old.text,
        )
        lines[index] = _line(cost, reservation)
        _write(root, lines)
    return cost


def release_session(root: Path, reservation: str) -> None:
    """The session never ran: remove its line, so it uses no pass and no place."""
    with _locked(root):
        lines = _read(root)
        del lines[_open_line(lines, reservation)]
        _write(root, lines)


__all__ = [
    "ALLOWED",
    "ALREADY_STARTED",
    "BAD_REFERENCE",
    "BAD_SETTING",
    "COST_RECORD",
    "NOT_AUTHORED",
    "NOT_ELIGIBLE",
    "NO_DOCUMENTS",
    "NO_RECORD",
    "OFF",
    "PASS_LIMIT",
    "SAME_TEXT",
    "SESSION_LIMIT",
    "CriticRecordError",
    "SessionDecision",
    "finish_session",
    "load_session_settings",
    "may_start_session",
    "read_critic_costs",
    "release_session",
    "reserve_session",
]
