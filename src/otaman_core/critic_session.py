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
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from otaman_core.proposal_chain import RevisionError, request_chain
from otaman_core.spec_gate import CriticCost, record_critic_cost
from otaman_core.verification_gates import (
    SESSION_HOOK,
    SessionSettings,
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
    #: The first request's stem, which the session counts under.
    proposal: str | None = None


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


def load_session_settings(root: Path) -> SessionSettings:
    """The program's settings. Off when absent; off and named when unreadable."""
    import yaml

    path = Path(root) / GATES_FILE
    try:
        text = path.read_text(encoding="utf-8")
        config = parse_verification_gates(yaml.load(text, Loader=_unique_key_loader()))
    except FileNotFoundError:
        return SessionSettings()
    except Exception as exc:  # noqa: BLE001 - whatever fails, the answer is off
        return SessionSettings(problems=(f"{GATES_FILE} cannot be read or parsed: {exc}",))
    hook = config.hooks.get(SESSION_HOOK)
    return hook.session if hook is not None and hook.session is not None else SessionSettings()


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
    pass_index: int,
) -> SessionDecision:
    def no(code: str, reason: str) -> SessionDecision:
        return SessionDecision(False, code, reason, proposal=chain[-1])

    if type(pass_index) is not int or not 1 <= pass_index <= settings.max_passes:
        return no(PASS_LIMIT, f"pass {pass_index} is not allowed: max-passes {settings.max_passes}")
    mine = [line for line in lines if line["change"] in chain]
    if any(line.get("critic") == critic and line.get("pass") == pass_index for line in mine):
        return no(ALREADY_STARTED, f"{critic} already had a session for pass {pass_index}")
    if settings.max_sessions and len(mine) >= settings.max_sessions:
        return no(
            SESSION_LIMIT,
            f"the limit of {settings.max_sessions} sessions per proposal (max-sessions) is reached",
        )
    return SessionDecision(True, ALLOWED, "", model=settings.model, proposal=chain[-1])


def _chain(root: Path, proposal: str) -> list[str] | SessionDecision:
    try:
        return request_chain(root, proposal)
    except RevisionError as exc:
        return SessionDecision(False, BAD_REFERENCE, str(exc))


def _switched_off(settings: SessionSettings) -> SessionDecision | None:
    if settings.problems:
        return SessionDecision(False, BAD_SETTING, "; ".join(settings.problems))
    if not settings.on:
        return SessionDecision(False, OFF, "critic sessions are not turned on for this program")
    return None


def may_start_session(
    root: Path, proposal: str, *, critic: str, pass_index: int
) -> SessionDecision:
    """May a session start now? Reserves nothing: for showing, not for starting.

    *root* is the otaman folder; *proposal* the message stem of the
    spec-change-request being critiqued.
    """
    settings = load_session_settings(root)
    if refusal := _switched_off(settings):
        return refusal
    chain = _chain(root, proposal)
    if isinstance(chain, SessionDecision):
        return chain
    try:
        if not (Path(root) / COST_RECORD).parent.is_dir():
            return _decide(settings, [], chain, critic, pass_index)
        with _locked(root):
            return _decide(settings, _read(root), chain, critic, pass_index)
    except (CriticRecordError, OSError) as exc:
        return SessionDecision(False, NO_RECORD, str(exc))


def reserve_session(
    root: Path,
    proposal: str,
    *,
    critic: str,
    pass_index: int,
    route: str | None = None,
) -> SessionDecision:
    """:func:`may_start_session`, and if allowed take the place in the same step."""
    settings = load_session_settings(root)
    if refusal := _switched_off(settings):
        return refusal
    chain = _chain(root, proposal)
    if isinstance(chain, SessionDecision):
        return chain
    try:
        with _locked(root):
            lines = _read(root)
            decision = _decide(settings, lines, chain, critic, pass_index)
            if not decision.allowed:
                return decision
            reservation = uuid.uuid4().hex
            cost = record_critic_cost(
                chain[-1],
                critic=critic,
                pass_index=pass_index,
                input_tokens=None,
                output_tokens=None,
                usd=None,
                at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                route=route,
                model=settings.model,
            )
            _write(root, [*lines, _line(cost, reservation)])
    except (CriticRecordError, OSError) as exc:
        return SessionDecision(False, NO_RECORD, str(exc))
    return SessionDecision(
        True, ALLOWED, "", model=settings.model, reservation=reservation, proposal=chain[-1]
    )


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
    "NO_RECORD",
    "OFF",
    "PASS_LIMIT",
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
