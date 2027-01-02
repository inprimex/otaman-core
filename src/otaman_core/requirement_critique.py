"""The state of a change's requirement critique, for the surfaces.

critique-depth-by-mistake-level 1.2. Read from three places: the program's
settings, the lines of ``critic-cost.jsonl``, and the result messages on the bus
(:data:`RESULT_TYPE`, which also records why a critique did not run). No gate
reads this: it never blocks.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from otaman_core import critic_session
from otaman_core.change_documents import documents_digest, requirement_documents
from otaman_core.frontmatter import is_cc_copy, parse, parse_bus_timestamp
from otaman_core.proposal_chain import _bus
from otaman_core.spec_gate import CriticCost
from otaman_core.verification_gates import KIND_REQUIREMENT

RESULT_TYPE = "spec-requirement-critique-result"
NOT_RUN = "not-run"
RUNNING = "running"
RESULT = "result"
#: ``verdict`` of a result message; ``not-run`` carries a ``reason`` instead of findings.
VERDICTS: tuple[str, ...] = ("pass", "has-comments", "fail", NOT_RUN)
#: Said with every result: level 4 is not looked for.
NOT_LOOKED_FOR = "not looked for: conflicts with code, data and other requirements"
#: The runner ends a session after 10 minutes; a minute more to record it.
_RUNNING_FOR = timedelta(minutes=11)


@dataclass(frozen=True)
class CritiqueState:
    """``status`` is :data:`RUNNING`, :data:`NOT_RUN` or :data:`RESULT`."""

    status: str
    #: Why it did not run. With a result: why no newer one was made.
    reason: str | None = None
    verdict: str | None = None
    findings: str | None = None
    level: int | None = None
    model: str | None = None
    pass_index: int | None = None
    #: True unless the result is known to be of the documents as they are now.
    earlier_text: bool = False
    #: All sessions of the change; ``None`` if any is unknown.
    usd: float | None = None
    sessions: int = 0
    message: str | None = None
    not_looked_for: str = NOT_LOOKED_FOR


def _messages(root: Path, change: str) -> list[tuple[datetime, str, dict[str, Any], str]]:
    bus = _bus(root)
    found = []
    for path in [*bus.glob("active/*.md"), *bus.glob("archive/**/*.md")]:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        if RESULT_TYPE not in text:
            continue
        front, body = parse(text)
        if front.get("type") != RESULT_TYPE or is_cc_copy(front):
            continue
        if str(front.get("change")) != change or front.get("verdict") not in VERDICTS:
            continue
        at = parse_bus_timestamp(front.get("timestamp")) or datetime.min.replace(tzinfo=UTC)
        found.append((at, path.stem, front, body.strip()))
    return sorted(found, key=lambda m: (m[0], m[1]))


def _started(line: CriticCost) -> datetime:
    return parse_bus_timestamp(line.at) or datetime.min.replace(tzinfo=UTC)


def requirement_critique_state(
    root: Path, change_dir: Path, *, now: datetime | None = None
) -> CritiqueState:
    """What to show for the change in *change_dir*. *root* is the otaman folder."""
    root, change_dir = Path(root), Path(change_dir)
    change = change_dir.name
    now = now or datetime.now(UTC)
    record_problem = None
    try:
        lines = [
            c
            for c in critic_session.read_critic_costs(root)
            if c.kind == KIND_REQUIREMENT and c.change == change
        ]
    except ValueError as exc:
        lines, record_problem = [], str(exc)
    usd = None
    if record_problem is None and all(c.usd is not None for c in lines):
        usd = round(sum(c.usd or 0.0 for c in lines), 6)
    totals: dict[str, Any] = {"usd": usd, "sessions": len(lines)}

    messages = _messages(root, change)
    results = [m for m in messages if m[2]["verdict"] != NOT_RUN]
    refused = [m for m in messages if m[2]["verdict"] == NOT_RUN]

    open_lines = [c for c in lines if c.outcome is None]
    if running := [c for c in open_lines if now - _started(c) <= _RUNNING_FOR]:
        line = running[-1]
        return CritiqueState(
            RUNNING, level=line.level, model=line.model, pass_index=line.pass_index, **totals
        )

    # why there is nothing newer than the last result: whatever happened after it
    since = results[-1][0] if results else datetime.min.replace(tzinfo=UTC)
    events: list[tuple[datetime, str]] = [
        (at, str(front.get("reason") or "no reason recorded"))
        for at, _, front, _ in refused
        if at >= since
    ]
    for line in lines:
        if _started(line) <= since:
            continue
        if line.outcome is None:
            events.append((_started(line), f"the session of pass {line.pass_index} is unfinished"))
        elif line.outcome != "completed":
            events.append(
                (_started(line), f"the session of pass {line.pass_index}: {line.outcome}")
            )
        elif not results:
            events.append((_started(line), "a session ended and no result was recorded"))
    reason = record_problem or (max(events, key=lambda e: e[0])[1] if events else None)

    if results:
        _, stem, front, body = results[-1]
        try:
            current = documents_digest(requirement_documents(change_dir))
        except (OSError, UnicodeError):
            current = None
        level, pass_index = front.get("level"), front.get("pass")
        return CritiqueState(
            RESULT,
            reason=reason,
            verdict=str(front["verdict"]),
            findings=body,
            level=level if isinstance(level, int) else None,
            model=str(front["model"]) if front.get("model") else None,
            pass_index=pass_index if isinstance(pass_index, int) else None,
            earlier_text=current is None or front.get("text") != current,
            message=stem,
            **totals,
        )

    if reason is None:
        settings = critic_session.load_session_settings(root, kind=KIND_REQUIREMENT)
        if settings.problems:
            reason = "; ".join(settings.problems)
        elif not settings.on:
            reason = "the requirement critique is not turned on for this program"
        else:
            reason = "no critique has been started for this change"
    return CritiqueState(NOT_RUN, reason=reason, **totals)


__all__ = [
    "NOT_LOOKED_FOR",
    "NOT_RUN",
    "RESULT",
    "RESULT_TYPE",
    "RUNNING",
    "VERDICTS",
    "CritiqueState",
    "requirement_critique_state",
]
