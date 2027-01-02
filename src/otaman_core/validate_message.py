#!/usr/bin/env python3
"""Validate bus message files against the otaman message schema.

Usage:
    python validate-message.py <message-file>           # validate one file
    python validate-message.py <bus-active-dir>          # validate all .md in dir
    python validate-message.py <project-root> --all      # validate all active messages

Exit codes:
    0 — all valid
    1 — validation errors found
    2 — file/dir not found
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from otaman_core.frontmatter import cc_recipients, parse_bus_timestamp
from otaman_core.proposal_chain import STEM_RE

try:
    import yaml
except ImportError:
    print("ERROR: PyYAML is required. Install with: pip install pyyaml", file=sys.stderr)
    sys.exit(2)

# ---------------------------------------------------------------------------
# Bus message frontmatter schema
# ---------------------------------------------------------------------------
# Required fields: id, from, to, type, timestamp
#
# Optional fields:
#
#   priority:   low | normal | high | urgent  (default: normal if absent)
#   status:     pending | read | resolved     (managed by the CLI; agents
#               should not set this manually)
#
#   reply-to:   <agent-name> | human
#     Present on task-assignment messages to declare which agent should
#     receive the task-complete reply. When absent, `otaman complete`
#     falls back to the `from:` field of the originating task-assignment.
#     Optional; valid values follow the same agent-name pattern as `from:`.
#
#   to:         all | human | <agent-name> | <agent-name>, <agent-name>, ...
#     Single agent name, comma-separated list, `human`, or `all`.
#     Broadcast whitelist — only these types may use `to: all`:
#       - contract-change
#       - emergency-halt
#       - agent-registry-change
#       - lifecycle-change
#       - spec-change-approved   (human SCR-approval broadcast; privileged)
#       - announce               (informational, non-privileged fleet notice)
#     Any other type using `to: all` triggers a validation error.
#
#   x-gate-waived: <violation-slug>
#     Optional. Written ONLY by the gate-waiver path to record, per action, that
#     a specific spec-lifecycle gate violation was waived (durable, recipient-
#     visible audit — spec-gate-hardening). Value is a kebab-case violation slug.
#
#   expects-response: true | false
#     Sender declares whether a reply is required. Default false (FYI semantics
#     preserved when absent). When true, the receiver MUST NOT ack as `resolved`
#     until a typed reply is sent. Reply routes via `reply-to:` (fallback: `from:`).
#     Constraint: `task-assignment` type MUST NOT set `expects-response: false`
#     (task-complete reply is always implied). Warning emitted when used with `to: all`.
#
#   response-effort: XS | S | M | L | XL
#     T-shirt sizing of expected receiver effort. Used by `otaman check` as a
#     tiebreaker within the same priority band (cheapest first). Defaults are
#     inferred from message type if absent.
#
#   response-deadline: <RFC-3339 with timezone>
#     Wall-clock SLA for the reply. ONLY meaningful when a human is in the
#     reply path (release windows, regulatory deadlines). Not meaningful for
#     agent-to-agent traffic — use `response-effort` for AI-to-AI ordering.
#     Example: 2026-06-04T18:00:00Z
#
#   repo: <repo-name>
#     Repo context for path-based dispatch. Required when `path:` is present;
#     otherwise optional and informational. Must match a `repos[].name` in
#     platform.yaml at dispatch time (loosely checked here — the dispatcher
#     enforces the strict check).
#
#   path: <relative-path> | [<path>, <path>, ...]
#     Optional, monorepo-path-ownership feature. When present, the bus
#     resolves the recipient via `owner-paths` on the named `repo:`,
#     overriding the `to:` field. Allowed only on these message types:
#       - task-assignment
#       - task-complete
#       - spec-change-request
#       - contract-change
#     For other types using `path:` is rejected — they have semantics
#     that don't fit per-path routing.
#
# Body format: Markdown. MUST contain a `## Subject: <text>` heading.
# ---------------------------------------------------------------------------

VALID_TYPES = {
    "info",
    "question",
    "contract-change",
    "spec-change",
    "spec-change-request",
    "spec-change-approved",
    "spec-change-rejected",
    "review-request",
    "task-assignment",
    "task-complete",
    "proposal",
    "post-commit-review",
    "emergency-halt",
    "agent-registry-change",
    # auto-session-spawn-on-bus-events §Q4
    "request-human-review",
    "human-decision",
    # outcome-and-solution-registries Appendix F.3 + G
    "outcome-estimate-requested",
    "outcome-estimates-ready",
    "outcome-cost-accepted",
    "outcome-cost-rejected",
    "outcome-status-changed",
    "solution-status-changed",
    "solution-recommendation",
    # outcome-proposal-routing
    "outcome-proposal",
    # spec-gate-hardening 1.4 — a targeted (to: human) triage item that `otaman
    # propose` enqueues for the human's awaiting-approval queue; `otaman check`
    # surfaces it. Not a broadcast (never to: all).
    "spec-approval-pending",
    # bus-writer-self-validation (ruling option b) — the informational,
    # non-privileged fleet broadcast type. Legit `to: all` notifications
    # (console dispatch-unblocked, decision-audit info, …) use this instead of
    # overloading `info` (which stays targeted). warn+allow is retired; other
    # non-broadcast types sent `to: all` are hard-refused at write time.
    "announce",
    # program-lifecycle-states D4 — audit broadcast of a program state transition.
    # Informational, NOT privileged: the transition itself is authority-gated in
    # the `otaman program …` command (approver role / tier / HITL); this message
    # only records {program, from_state, to_state, actor, reason?}.
    "lifecycle-change",
    # delivery-authorization-envelope 1.1 (Layer 2 — loud halts). An agent
    # reaching a human decision it cannot resolve emits this BEFORE/at blocking,
    # rather than freezing silently on an interactive prompt. Not privileged (it
    # ASKS for a decision, it does not assert one). Required decision-fields are
    # enforced below: `decision`, `blocks`, `unblock-condition` (the emitting
    # agent is the standard `from`).
    "decision-required",
    # security-gates-hook-c 1.6 — Hook C's own per-PR result record (per-layer
    # verdicts, deterministic-vs-observer disagreement flags, suppression audit),
    # a surface distinct from JTBD-57's spec-proposal critique (ruling
    # 20260930T210003). Non-privileged (it reports tool results, asserts no human
    # decision). Schema + the derived blocked verdict live in
    # otaman_core.security_gate_report; plugin emits it (1.7), cli renders it.
    "security-gate-report",
    # spec-proposal-constitutional-gate: the Stage-2 critic's verdict on a
    # spec-change-request, critic agent -> proposer + human queue. plugin writes it,
    # cli renders it on the console proposal row and in spec status.
    "spec-proposal-critique-result",
    # critique-depth-by-mistake-level: the verdict on an authored requirement, or why
    # there is none. plugin writes it, core's requirement_critique reads it.
    "spec-requirement-critique-result",
}

#: decision-required carries four pieces of information (the delta): the agent
#: (the standard `from`), the decision needed, the task/change it blocks, and
#: what would unblock it. These are the frontmatter keys for the latter three.
_DECISION_REQUIRED_FIELDS = ("decision", "blocks", "unblock-condition")

# Privileged types: these assert that a human made a decision. Forging one
# defeats the platform's HITL guarantee (security GAP finding F012, 2026-07-04)
# — the validator therefore requires from: human on all of them.
PRIVILEGED_TYPES = frozenset(
    {
        "human-decision",
        "spec-change-approved",
        "spec-change-rejected",
        "emergency-halt",
    }
)

# Machine-emitted types: valid, but written by a verb or a daemon that owns the payload,
# never typed by hand. The single home for the hand-sendable/machine distinction (ruled
# 2026-10-03, spec-agent, from cli's drift incident 20261003T082359): cli's `otaman send`
# allow-list was a second copy of this fact, and it fell behind — `decision-required` went
# missing while every agent's rules make emitting it a DUTY before blocking, so the emit
# exited 2 and an agent could not announce a halt (the silent-halt class the duty exists to
# prevent). cli now imports :data:`HAND_SENDABLE_TYPES` and deletes its copy.
#
# Declared as the EXPLICIT set (not its complement) and hand-sendable is DERIVED, so the
# fail direction is safe: a new type left unclassified defaults to hand-sendable (an agent
# can send it) rather than silently unsendable — the two failure modes are asymmetric, and
# a forgotten hand-sendable type is an invisible halt while a forgotten machine type is at
# most one odd hand-written message machinery ignores (visible noise). When a change moves
# a type across this line, it rides the change that alters the emitting machinery.
MACHINE_EMITTED_TYPES: frozenset[str] = frozenset(
    {
        # the outcome engine's lifecycle — `otaman accept-cost`/`reject-cost`/estimate flow
        "outcome-estimate-requested",
        "outcome-estimates-ready",
        "outcome-cost-accepted",
        "outcome-cost-rejected",
        "outcome-status-changed",
        "solution-status-changed",
        "solution-recommendation",
        # the agent registry, on a registration change
        "agent-registry-change",
        # the security gate and fswatch's post-commit hook
        "security-gate-report",
        "post-commit-review",
        # the critique's result command, which derives the verdict from the findings
        "spec-proposal-critique-result",
        "spec-requirement-critique-result",
        # the spec lifecycle's own notices, emitted by the stage machine
        "spec-approval-pending",
        "request-human-review",
    }
)

#: Types a person or agent hand-sends via ``otaman send`` — DERIVED as the complement, so
#: a newly added type is hand-sendable unless explicitly classified as machinery (the
#: fail-safe direction). ``cli`` imports this directly instead of mirroring it.
HAND_SENDABLE_TYPES: frozenset[str] = (
    frozenset(VALID_TYPES) - PRIVILEGED_TYPES - MACHINE_EMITTED_TYPES
)

_HUMAN_SENDER = "human"

VALID_PRIORITIES = {"low", "normal", "high", "urgent"}
VALID_RESPONSE_EFFORTS = {"XS", "S", "M", "L", "XL"}

# Types that may carry a `path:` field for monorepo-path-ownership routing.
PATH_ELIGIBLE_TYPES = frozenset(
    {
        "task-assignment",
        "task-complete",
        "spec-change-request",
        "contract-change",
    }
)

REQUIRED_FIELDS = {"id", "from", "to", "type", "timestamp"}

# RFC 3339 / ISO-8601 with mandatory timezone offset or Z
_RFC3339_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}"
    r"(\.\d+)?"
    r"(Z|[+-]\d{2}:\d{2})$"
)


# Message types that may legitimately address ``to: all`` (fleet-wide state
# notifications). ``spec-change-approved`` is the human's SCR-approval broadcast
# (approve.py → to: all) — omitting it made every approval audit record fail this
# very validator (tenant-defect-report B4). Keep the cli's mirror list in sync.
_BROADCAST_TYPES = frozenset(
    {
        "contract-change",
        "emergency-halt",
        "agent-registry-change",
        "lifecycle-change",
        "spec-change-approved",
        # informational, non-privileged fleet broadcast (bus-writer-self-validation
        # ruling option b) — the home for legit to:all notifications that are not
        # state transitions or privileged approvals.
        "announce",
    }
)
#: Longest subject a sender may write. Calibrated by cli-agent against the live
#: bus for cli #349 and re-measured here before adopting: of 11,018 messages
#: carrying a ``## Subject:`` line, the longest real subject is 291 characters
#: and p99 is 190, so 400 refuses nothing that was ever written on purpose.
#: A subject past it is almost always a command's output substituted into the
#: argument by the shell.
SUBJECT_MAX_LEN = 400

#: A CLI usage banner inside a subject means a command RAN inside the argument
#: and printed its help into it.
_SUBJECT_USAGE_BANNER = re.compile(r"\busage:\s*otaman\b", re.IGNORECASE)

#: cli's ``UI.error`` marker, INDENTED — the splice fingerprint.
#:
#: ``otaman_cli/ui.py:82`` prints ``f"  {RED}[!]{RESET} {msg}"``, so every cli
#: refusal carries two leading spaces. When bash splices that stderr into a
#: double-quoted ``--subject``, the indentation travels with it; the marker's own
#: leading whitespace is what distinguishes OUTPUT from PROSE about the output.
#:
#: Measured over 2637 distinct live subjects (2026-12-27): 5 contain ``[!]``.
#: Requiring 2+ preceding whitespace refuses 3 of 3 splices and allows 2 of 2
#: legitimate subjects that DISCUSS the marker — including cli-agent's own
#: message supplying the ui.py citation this pattern rests on. A bare ``[!]``
#: substring check, which cli-agent proposed as needing no carve-out, would have
#: refused both of those. The guard must not block the reports that fix it; the
#: 2026-12-25 incident already included a splice inside a message about splices
#: (spec-agent 20261225T142906).
_SUBJECT_CLI_ERROR_SPLICE = re.compile(r"\s{2,}\[!\]")


def subject_refusal(subject: str) -> str | None:
    """Why this subject must not be sent, or ``None``.

    The single home for the rule. A backticked command inside a double-quoted
    ``--subject`` is executed by bash and its stdout spliced into the argument,
    which then becomes the message stem — five occurrences in three days, one of
    them inside a message *about* the mistake (spec-agent 20261225T142906).

    Implemented first in otaman-cli (#349, bash ``otaman send``) and then again
    in otaman-plugin (#155, the MCP transport), which deferred to cli's
    thresholds rather than re-deriving them and pinned the agreement by test.
    Two implementations of one rule is the two-consumer case, so it lives here
    and both consume it; cli-agent and core-agent agreed core is the right home
    (20261225T153911).

    Callers holding the RAW subject string should prefer this — it can see a
    newline, which the rendered message cannot distinguish from the body
    starting. :func:`validate_message_content` applies the rendered-form
    equivalent so the rule still binds on a message that reaches disk another
    way.
    """
    if "\n" in subject or "\r" in subject:
        return (
            "the subject contains a newline, which a subject never does and command "
            "output always does. A backticked command inside a double-quoted "
            "--subject is RUN by bash and its stdout spliced in."
        )
    if len(subject) > SUBJECT_MAX_LEN:
        return (
            f"the subject is {len(subject)} characters; the longest real one on this "
            f"bus is 291 and the limit is {SUBJECT_MAX_LEN}. That length is usually "
            "a command's output substituted into the argument."
        )
    if _SUBJECT_USAGE_BANNER.search(subject):
        return (
            "the subject contains a CLI usage banner, which means a command ran "
            "inside the argument and printed its help into it."
        )
    if _SUBJECT_CLI_ERROR_SPLICE.search(subject):
        return (
            "the subject contains an INDENTED '[!]' — cli's UI.error marker with its "
            "own two-space indent (otaman_cli/ui.py:82), which means a command ran "
            "inside the argument and its refusal was spliced in. Quoting the marker "
            "inline in prose is fine; it is the leading whitespace that marks output."
        )
    return None


_REPLY_TO_PATTERN = re.compile(r"^[a-z][a-z0-9-]+-agent$|^human$")

# spec-gate-hardening 1.5: `x-gate-waived: <violation-slug>` — an optional field
# written ONLY by the gate-waiver path, recording which gate violation was waived
# (per-action, durable, recipient-visible). The value is a kebab-case violation
# slug (e.g. `no-valid-approval`). Validated like every other field so the
# bus-writer pre-write gate admits it instead of rejecting it as unknown.
_GATE_WAIVED_SLUG = re.compile(r"^[a-z][a-z0-9-]*[a-z0-9]$")


def validate_message(
    filepath: Path, known_agents: set[str] | None = None
) -> tuple[list[str], list[str]]:
    """Validate a single bus message file.

    Returns (errors, warnings). Errors block the message; warnings are advisory.
    """
    try:
        content = filepath.read_text(encoding="utf-8")
    except OSError as e:
        return [f"Cannot read file: {e}"], []

    return validate_message_content(content, known_agents)


def validate_message_before_write(content: str, known_agents: set[str] | None = None) -> list[str]:
    """Write-time validation gate: return the blocking ERRORS for a rendered message.

    The library call every bus WRITER invokes on a message's complete rendered
    ``content`` (frontmatter framing + body) BEFORE writing it to disk
    (bus-writer-self-validation 1.1). An empty list means the message is safe to
    write; a non-empty list means REFUSE the write and surface each error to the
    sender — the platform must never write a message its own validator would
    reject. Applies the exact same rules as :func:`validate_message` /
    :func:`validate_message_content` (including the broadcast-type table). Only
    errors are returned; warnings are advisory and never block a write — call
    :func:`validate_message_content` directly when the caller also wants them.
    """
    errors, _warnings = validate_message_content(content, known_agents)
    return errors


#: Recipients that are legal but are NOT agents in ``agents.yaml``: the human, and
#: the broadcast pseudo-recipient. Exempt from the roster check in BOTH the ``to:``
#: and ``cc:`` paths.
#:
#: One home because it was briefly two. core #142 extended the roster check to
#: ``cc:`` and inlined this tuple a second time, ten lines from the first — caught
#: by cli-agent reading the fix (20261210T145426). Two copies of one exemption rule
#: is the same shape as the five hardcoded ack-suffix filters, in the file that had
#: just de-duplicated a different parse.
NON_AGENT_RECIPIENTS: tuple[str, ...] = ("human", "all")


def validate_message_content(
    content: str, known_agents: set[str] | None = None
) -> tuple[list[str], list[str]]:
    """Validate bus message *content* directly, without requiring a file on disk.

    This is the core the file-based :func:`validate_message` wraps. Exposing
    it separately lets callers validate a message **before** it is written —
    e.g. a PreToolUse hook can pass the ``tool_input.content`` of a pending
    Write/Edit targeting ``.agents/bus/**`` here and block the call on error,
    which file-based validation cannot do (it only ever runs after the file
    already exists). See ``main()``'s ``--stdin`` mode for the CLI entry
    point a non-Python hook can shell out to.

    Returns (errors, warnings). Errors block the message; warnings are advisory.
    """
    errors: list[str] = []
    warnings: list[str] = []

    # Parse frontmatter
    fm_match = re.match(r"^---\n(.+?)\n---", content, re.DOTALL)
    if not fm_match:
        return ["Missing YAML frontmatter (expected --- ... --- at start of file)"], []

    try:
        fm = yaml.safe_load(fm_match.group(1))
    except yaml.YAMLError as e:
        return [f"Invalid YAML frontmatter: {e}"], []

    if not isinstance(fm, dict):
        return ["Frontmatter must be a YAML mapping"], []

    # Required fields
    for field in REQUIRED_FIELDS:
        if field not in fm:
            errors.append(f"Missing required field: {field}")

    # timestamp must carry a PARSEABLE value, not just be present (cli #234 finding):
    # REQUIRED_FIELDS checks presence, so an empty `timestamp:` validated clean and
    # produced messages that cannot be aged, archived, or ordered. Validate the value
    # through the canonical parser so the writer refuses it at source.
    if "timestamp" in fm and parse_bus_timestamp(fm.get("timestamp")) is None:
        errors.append(
            f"timestamp must be a parseable ISO-8601 value, got {fm.get('timestamp')!r} "
            "(an empty or malformed timestamp cannot be aged, archived, or ordered)"
        )

    # Type validation
    msg_type = fm.get("type")
    if msg_type and msg_type not in VALID_TYPES:
        errors.append(f"Unknown type: '{msg_type}' (valid: {', '.join(sorted(VALID_TYPES))})")

    # F012: privileged types assert a human decision — only from: human may send them.
    if msg_type in PRIVILEGED_TYPES:
        from_field = fm.get("from")
        if from_field != _HUMAN_SENDER:
            errors.append(
                f"type '{msg_type}' is privileged and may only be sent with from: human "
                f"(got from: {from_field!r}); this guards the platform's HITL guarantee"
            )

    # spec-proposal-constitutional-gate 1.10: only the shape is checked here; whether
    # the named request exists and is the sender's is proposal_chain's question.
    if msg_type == "spec-change-request" and "revises" in fm:
        revises = fm["revises"]
        if not (isinstance(revises, str) and STEM_RE.fullmatch(revises)):
            errors.append(f"revises must be the message stem of one request, got {revises!r}")
        elif revises == fm.get("id"):
            errors.append(f"revises names the request itself: {revises!r}")

    # proposal-sensitivity-class 1.1: shape only; which classes exist is the
    # program's question (otaman_core.sensitivity).
    if msg_type == "spec-change-request" and "sensitivity" in fm:
        value = fm["sensitivity"]
        if not (isinstance(value, str) and value.strip()):
            errors.append(f"sensitivity must be one class name, got {value!r}")

    # critique-depth-by-mistake-level 1.2: what the surfaces read back
    if msg_type == "spec-requirement-critique-result":
        needed = ["change", "verdict"]
        needed += (
            ["reason"] if fm.get("verdict") == "not-run" else ["level", "model", "pass", "text"]
        )
        errors.extend(
            f"{msg_type} must carry '{key}'" for key in needed if fm.get(key) in (None, "")
        )
        if fm.get("verdict") not in (None, "pass", "has-comments", "fail", "not-run"):
            errors.append(f"unknown verdict {fm.get('verdict')!r}")

    # delivery-authorization-envelope 1.1: a decision-required must NAME the
    # decision it is asking for — a bare "I am blocked" with no decision, blocked
    # work, or unblock condition is the silent-freeze this type exists to replace.
    if msg_type == "decision-required":
        for field in _DECISION_REQUIRED_FIELDS:
            value = fm.get(field)
            if value is None or not str(value).strip():
                errors.append(
                    f"decision-required must carry '{field}': it names the agent (from), the "
                    f"decision, the task/change it blocks, and what would unblock it"
                )

    # Priority validation
    priority = fm.get("priority")
    if priority and priority not in VALID_PRIORITIES:
        errors.append(
            f"Unknown priority: '{priority}' (valid: {', '.join(sorted(VALID_PRIORITIES))})"
        )

    # Status validation (legacy field, still accepted)
    status = fm.get("status")
    if status and status not in ("pending", "read", "resolved"):
        errors.append(f"Unknown status: '{status}' (valid: pending, read, resolved)")

    # reply-to: optional routing field
    reply_to = fm.get("reply-to")
    if reply_to is not None:
        if not _REPLY_TO_PATTERN.match(str(reply_to)):
            errors.append(
                f"Invalid reply-to: '{reply_to}' — must be an agent name "
                "(e.g. 'core-agent') or 'human'"
            )

    # x-gate-waived: optional per-action gate-waiver marker (spec-gate-hardening 1.5)
    gate_waived = fm.get("x-gate-waived")
    if gate_waived is not None:
        if not isinstance(gate_waived, str) or not _GATE_WAIVED_SLUG.match(gate_waived):
            errors.append(
                f"Invalid x-gate-waived: '{gate_waived}' — must be a kebab-case "
                "violation slug (e.g. 'no-valid-approval')"
            )

    # expects-response: optional boolean
    expects_response = fm.get("expects-response")
    if expects_response is not None:
        if not isinstance(expects_response, bool):
            errors.append(
                f"Invalid expects-response: '{expects_response}' — must be a boolean (true or false)"  # noqa: E501
            )
        elif not expects_response and msg_type == "task-assignment":
            errors.append(
                "task-assignment messages implicitly require a task-complete reply; "
                "setting expects-response: false is invalid"
            )

    # response-effort: optional enum
    response_effort = fm.get("response-effort")
    if response_effort is not None:
        if str(response_effort) not in VALID_RESPONSE_EFFORTS:
            errors.append(
                f"Invalid response-effort: '{response_effort}' "
                f"(valid: {', '.join(sorted(VALID_RESPONSE_EFFORTS))})"
            )

    # response-deadline: optional RFC 3339 with timezone
    response_deadline = fm.get("response-deadline")
    if response_deadline is not None:
        if not _RFC3339_RE.match(str(response_deadline)):
            errors.append(
                f"Invalid response-deadline: '{response_deadline}' — "
                "must be RFC 3339 / ISO-8601 with timezone (e.g. 2026-06-04T18:00:00Z)"
            )

    # path: optional monorepo-path-ownership routing field
    path_field = fm.get("path")
    if path_field is not None:
        if msg_type and msg_type not in PATH_ELIGIBLE_TYPES:
            errors.append(
                f"'path:' field is not allowed on type '{msg_type}'; "
                f"only {sorted(PATH_ELIGIBLE_TYPES)} may use path-based routing"
            )
        if isinstance(path_field, str):
            if not path_field.strip():
                errors.append("path: must be a non-empty string when scalar")
        elif isinstance(path_field, list):
            if len(path_field) == 0:
                errors.append("path: list must contain at least one entry")
            elif not all(isinstance(p, str) and p.strip() for p in path_field):
                errors.append("path: every list entry must be a non-empty string")
        else:
            errors.append(
                f"path: must be a string or a list of strings, got {type(path_field).__name__}"
            )
        # path requires repo: context for the dispatcher to resolve owner-paths.
        repo_field = fm.get("repo")
        if not isinstance(repo_field, str) or not repo_field.strip():
            errors.append(
                "'path:' requires a 'repo:' field naming the platform.yaml "
                "repo whose owner-paths the path is relative to"
            )

    # to: field — agent name validation and broadcast whitelist
    to_field = fm.get("to", "")

    if known_agents:
        if to_field and to_field not in NON_AGENT_RECIPIENTS:
            recipients = [r.strip() for r in to_field.split(",") if r.strip()]
            unknown = [
                r for r in recipients if r not in known_agents and r not in NON_AGENT_RECIPIENTS
            ]
            if unknown:
                errors.append(f"Unknown recipient agent(s): {unknown!r} (not in agents.yaml)")

        # cc: is the SAME rule applied to the field it was never extended to.
        # Reported by cli-agent (20261210T142444) after their own typo: an
        # `otaman send --cc spec-azgent` reported "CC copies: 3 written" and wrote a
        # file addressed to an identity no `otaman check` runs as. It validated
        # because each CC copy carries the REAL primary in `to:`, so the bad name in
        # `cc:` was never looked at — undeliverable, pending forever, and reported
        # as success. Read through :func:`cc_recipients` rather than re-parsing, so
        # the string-or-list shapes stay normalised in one place.
        cc_unknown = [
            name
            for name in cc_recipients(fm)
            if name not in known_agents and name not in NON_AGENT_RECIPIENTS
        ]
        if cc_unknown:
            errors.append(
                f"Unknown CC recipient agent(s): {cc_unknown!r} (not in agents.yaml). "
                "A CC copy addressed to an unknown identity is undeliverable: no "
                "'otaman check' runs as that name, so it stays pending forever."
            )

    # Broadcast whitelist check (always; not gated on known_agents)
    msg_type = fm.get("type", "")
    if to_field == "all" and msg_type and msg_type not in _BROADCAST_TYPES:
        errors.append(
            f"Message type '{msg_type}' must not use 'to: all'; "
            f"only {sorted(_BROADCAST_TYPES)} may broadcast. "
            "Use a specific agent name or comma-separated list instead."
        )

    # Warning: broadcast + expects-response: true is best-effort, not a strict contract
    if to_field == "all" and expects_response is True:
        warnings.append(
            "broadcast with expects-response: true is best-effort; "
            "verify you intend multi-response semantics"
        )

    # Subject line check
    body = content.split("---", 2)[-1] if content.count("---") >= 2 else ""
    body_lines = body.splitlines()
    subject_idx = next(
        (i for i, line in enumerate(body_lines) if line.strip().startswith("## Subject:")),
        None,
    )
    if subject_idx is None:
        errors.append("Missing '## Subject:' line in message body")
    else:
        subject = body_lines[subject_idx].strip()[len("## Subject:") :].strip()
        if refusal := subject_refusal(subject):
            errors.append(f"Refusing the subject — {refusal}")
        # The rendered-form equivalent of the newline check. A subject carrying a
        # newline writes its tail as the next line, so a NON-BLANK line directly
        # after the heading is the symptom. Measured across the live bus before
        # adopting: 11,009 of 11,018 messages put a blank line there, and all 9
        # that do not are the defect itself — six with command output spliced in
        # (`Usage:`, captured box-drawing) and three with a multi-line subject.
        # Zero false positives, so this is an error rather than a warning.
        elif subject_idx + 1 < len(body_lines) and body_lines[subject_idx + 1].strip():
            errors.append(
                "Refusing the subject — the line directly after '## Subject:' is not "
                "blank, which means the subject ran onto a second line. A subject is "
                "always one line; command output never is."
            )

    return errors, warnings


def load_known_agents(project_root: Path) -> set[str]:
    """Load agent names from agents.yaml if available."""
    agents_file = project_root / ".agents" / "agents.yaml"
    if not agents_file.exists():
        return set()
    try:
        with open(agents_file, encoding="utf-8") as f:
            data = yaml.safe_load(f)
        if isinstance(data, dict) and "agents" in data:
            return {a["name"] for a in data["agents"] if isinstance(a, dict) and "name" in a}
    except (OSError, yaml.YAMLError):
        pass
    return set()


from otaman_core._resolve import (  # noqa: E402 — shared resolver re-export
    find_maestro_root as find_project_root,
)

#: Every flag this module's CLI accepts, grouped by the branch that reads it.
#:
#: ONE definition, read by BOTH the branches and the unknown-flag check. That
#: coupling is the point: for a hand-rolled parser the if-chain IS the only
#: description of the flag set, so extracting a constant and leaving the branches
#: comparing literals would manufacture exactly the duplication cli-agent spent a
#: night removing from argparse commands (their rule, and its inversion for this
#: parser style, is register gap 8 / cli #379).
KNOWN_CLI_FLAGS: dict[str, tuple[str, ...]] = {
    "help": ("-h", "--help"),
    "stdin": ("--stdin",),
    "all": ("--all",),
}

_ALL_KNOWN_FLAGS: frozenset[str] = frozenset(
    flag for group in KNOWN_CLI_FLAGS.values() for flag in group
)


def _unknown_flags(argv: list[str]) -> list[str]:
    """Flag-shaped tokens this CLI does not accept, in order, deduped.

    A bare ``-`` means stdin by convention and a negative number is not a
    mistyped flag, so neither counts — the same two exemptions
    :mod:`otaman_core.argparse_flags` makes for argparse commands.
    """
    out: list[str] = []
    for token in argv:
        if not token.startswith("-") or token == "-":
            continue
        if token in _ALL_KNOWN_FLAGS or token in out:
            continue
        if re.fullmatch(r"-\d+(?:\.\d+)?", token):
            continue
        out.append(token)
    return out


_USAGE = """usage: python3 -m otaman_core.validate_message <target> [--all]
       python3 -m otaman_core.validate_message --stdin

Validate bus message(s) against the shared schema.

  <target>   a message file, a bus directory, or a project root
  --all      validate every message found under <target>
  --stdin    validate content read from stdin, with no file on disk --
             the form a PreToolUse hook shells out to before allowing a
             Write/Edit into .agents/bus/** (F012)
  -h/--help  print this and exit without validating anything
"""


def main() -> int:
    # --help must ANSWER, not fall through to the work. Without this, argv[1] is
    # taken as a path and `--help` reports "Not found: <cwd>/--help" (exit 2) --
    # the cautious keystroke behaving like a mistyped one. The fleet form of this
    # is worse than confusing output: cli measured --help executing the command in
    # 7 of 72 verbs (cli #357/#358), and on installed v0.5.24
    # `otaman human remove --help` reaches the sudo mechanism and reports
    # "[+] removed --help" (cli broadcast 20261225T180802, fixed cli #360).
    if any(a in KNOWN_CLI_FLAGS["help"] for a in sys.argv[1:]):
        print(_USAGE, end="")
        return 0

    # A flag-shaped token core does not know is a TYPO, not a path. Without this
    # it is taken as the target and reported as "Not found: <cwd>/--al", sending
    # the reader after a file they never named. Last instance in the fleet of the
    # class cli closed across all 72 of its verbs tonight (#360-#378).
    if unknown := _unknown_flags(sys.argv[1:]):
        print(
            f"ERROR: unknown option(s) {', '.join(unknown)}. "
            f"This command accepts {', '.join(sorted(_ALL_KNOWN_FLAGS))} "
            "and a target path.",
            file=sys.stderr,
        )
        print(_USAGE.rstrip(), file=sys.stderr)
        return 2

    if len(sys.argv) >= 2 and sys.argv[1] in KNOWN_CLI_FLAGS["stdin"]:
        # Validate content read from stdin, without a file on disk. Intended
        # for a PreToolUse hook to shell out to before allowing a Write/Edit
        # into .agents/bus/** to complete (F012): e.g.
        #   python3 -m otaman_core.validate_message --stdin <<< "$tool_input_content"
        content = sys.stdin.read()
        project_root = find_project_root(Path.cwd())
        known_agents = load_known_agents(project_root) if project_root else set()
        errors, warnings = validate_message_content(content, known_agents)
        for w in warnings:
            print(f"WARNING: {w}", file=sys.stderr)
        if errors:
            for e in errors:
                print(f"ERROR: {e}", file=sys.stderr)
            return 1
        print("OK")
        return 0

    if len(sys.argv) < 2:
        print(
            _USAGE.rstrip(),
            file=sys.stderr,
        )
        return 2

    target = Path(sys.argv[1]).resolve()
    validate_all = any(a in KNOWN_CLI_FLAGS["all"] for a in sys.argv)

    # Determine what to validate
    files_to_check: list[Path] = []

    if target.is_file():
        files_to_check = [target]
    elif target.is_dir():
        if validate_all:
            # Treat as project root
            bus_dir = target / ".agents" / "bus" / "active"
            if not bus_dir.is_dir():
                print(f"ERROR: No bus directory at {bus_dir}", file=sys.stderr)
                return 2
            files_to_check = sorted(bus_dir.glob("*.md"))
        else:
            # Treat as bus directory
            files_to_check = sorted(target.glob("*.md"))
    else:
        print(f"ERROR: Not found: {target}", file=sys.stderr)
        return 2

    if not files_to_check:
        # Zero messages validated is NOT a pass. no-silent-success clause 2: an
        # unperformed check never renders OK. The text was already honest, but
        # exit 0 is indistinguishable from "every message is valid", so a CI job
        # or script gating on this passed having checked nothing — which is the
        # shape cli-agent reported in `otaman doctor --json` (22 of 58 checks
        # skipped, 3 FAILs hidden, 20261226T052625).
        #
        # Safe to return non-zero: measured 2026-12-26, every consumer in the
        # fleet uses the LIBRARY entry points (validate_message_content,
        # validate_message_before_write, load_known_agents) and nothing invokes
        # this `--all` CLI path programmatically.
        print(
            f"ERROR: no message files found under {target} — nothing was validated, "
            "so this is not a pass. Point --all at a directory containing *.md bus "
            "messages, or validate a single file by path.",
            file=sys.stderr,
        )
        return 2

    # Try to load known agents for richer validation
    project_root = find_project_root(target)
    known_agents = load_known_agents(project_root) if project_root else set()

    total_errors = 0
    total_warnings = 0
    for filepath in files_to_check:
        errors, warnings = validate_message(filepath, known_agents)
        if errors:
            total_errors += len(errors)
            total_warnings += len(warnings)
            print(f"INVALID: {filepath.name}")
            for err in errors:
                print(f"  ERROR: {err}")
            for warn in warnings:
                print(f"  WARNING: {warn}")
        elif warnings:
            total_warnings += len(warnings)
            print(f"WARNING: {filepath.name}")
            for warn in warnings:
                print(f"  WARNING: {warn}")
        else:
            print(f"OK: {filepath.name}")

    if total_errors:
        print(
            f"\n{total_errors} error(s), {total_warnings} warning(s) in {len(files_to_check)} file(s)"  # noqa: E501
        )
        return 1
    elif total_warnings:
        print(f"\n0 errors, {total_warnings} warning(s) in {len(files_to_check)} file(s)")
        return 0
    else:
        print(f"\nAll {len(files_to_check)} message(s) valid")
        return 0


if __name__ == "__main__":
    sys.exit(main())
