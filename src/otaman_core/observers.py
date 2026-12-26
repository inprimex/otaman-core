"""The canonical ``observers:`` shape and trigger vocabulary.

observers-schema-ratification tasks 1.1-1.2.

This module is the single home (two-consumer rule) for what an ``observers:``
entry in ``platform.yaml`` means, consumed by the plugin post-commit hook
(observers 2.1-2.2), the cli config-time validation + doctor (3.1), and the
platform-schema mirror in ``schemas/platform-schema.yaml``.

**The defect this closes.** The hook honoured flat strings and refused maps; the
schema accepted maps and rejected strings. Both were locally reasonable and
jointly produced a config nobody could write correctly — ``observers:
[cto-reviewer]`` was schema-invalid and hook-honoured, while ``observers:
[{role: cto-reviewer, triggers: [...]}]`` was schema-valid and hook-refused
(measured, deploy 20261008T090603 / incident 20261008T090540). The shape is
therefore stated ONCE, here, and every consumer reads it (design D1, D3).

The shape:

- an item is a bare string, which is exact sugar for ``{role: <that string>}``;
- or a map with ``role`` and an optional ``triggers`` list;
- an ABSENT ``triggers`` means every kind in :data:`TRIGGER_KINDS`, so a bare
  name and its expanded map form carry identical meaning (design D2);
- an explicitly EMPTY ``triggers`` is an error, not a silent subscription to
  nothing — the silent-failure class this platform forbids (design D2).

Shell consumers (plugin's ``post-commit-hook.sh`` is bash) read the vocabulary
without hardcoding a copy, answering plugin-agent 20261210T102626::

    python3 -m otaman_core.observers --triggers     # one kind per line

That keeps ONE home: a consumer that cannot import Python still never restates
the enum.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

#: The canonical declarable trigger kinds. This tuple is the single home: the
#: ``platform-schema.yaml`` enum mirrors it (guarded by
#: ``tests/test_observers_schema.py``, which fails if the two drift) and every
#: consumer asserts against it rather than an inline copy (seam 4.1).
#:
#: The eight emittable kinds are exactly what plugin's ``post-commit-hook.sh``
#: derives at lines 54-98 (measured by plugin-agent, 20261210T102626).
#:
#: ``pr`` was the ninth and is GONE (design D4, task 1.3). No consumer could emit
#: it — a post-commit hook has no PR event at commit time — so a tenant could
#: declare an observer that was correct, silent and undiagnosable. The inventory
#: found no surface needing it emittable; it found a PRODUCER writing it, plugin's
#: scan generator, which stopped first (plugin #141, sequence
#: observers-pr-enum-removal step 1/2) so that no freshly scanned config would
#: fail ``otaman validate`` the moment this enum lost the value.
TRIGGER_KINDS: tuple[str, ...] = (
    "spec-change",
    "architecture-change",
    "dependency-update",
    "auth-change",
    "infra-change",
    "dockerfile-change",
    "ci-change",
    "code-change",
)

#: Kinds that still validate but no consumer can emit (design D4). Declaring one
#: yields a subscription that is correct, silent and undiagnosable, so validation
#: WARNS on it while it is still accepted.
#:
#: EMPTY as of the ``pr`` removal, which is what makes the 5.5 vocabulary-equality
#: gate hold by construction: declarable == emittable, with nothing in between.
#: Kept as a declared surface rather than deleted — :func:`unemittable` and its
#: consumers (cli's doctor/validate warn branch, plugin's hook tripwire) are the
#: mechanism for the NEXT kind that has to leave, and rebuilding that path under
#: time pressure is how a removal becomes a silent break.
PENDING_REMOVAL: tuple[str, ...] = ()

#: The kinds a consumer can actually emit — :data:`TRIGGER_KINDS` minus what is
#: on its way out. This is the set spec-agent's 5.5 gate asserts equal to the
#: consumer-emittable set, and the set an absent ``triggers`` subscribes to.
EMITTABLE_KINDS: tuple[str, ...] = tuple(k for k in TRIGGER_KINDS if k not in PENDING_REMOVAL)


#: The role-name shape, same in both declaration forms. Single home: the
#: ``platform-schema.yaml`` pattern mirrors this and the drift guard fails if they
#: diverge. The parser enforces it so a row cannot be accepted by one validator and
#: refused by the other — which is the 5.1 gate's whole assertion.
ROLE_PATTERN: str = "^[a-z][a-z0-9-]{1,63}$"

_ROLE_RE = re.compile(ROLE_PATTERN)


class ObserversError(ValueError):
    """An ``observers:`` block that the canonical shape does not permit."""


@dataclass(frozen=True)
class Observer:
    """One resolved observer subscription.

    ``triggers`` is always populated — the absent-means-all expansion (D2) happens
    at parse time, so no consumer has to re-derive the default and none can get it
    wrong. A consumer scopes notification by membership in this tuple.
    """

    role: str
    triggers: tuple[str, ...]

    def matches(self, kinds: Sequence[str]) -> bool:
        """Whether a commit emitting ``kinds`` notifies this observer."""
        return any(k in self.triggers for k in kinds)


def parse_observers(config: Mapping[str, Any]) -> tuple[Observer, ...]:
    """Parse the top-level ``observers:`` block (absent -> no observers).

    Accepts every form the canonical shape permits and refuses, loudly, only what
    it excludes — a consumer may not honour a narrower shape than this (D3).
    """
    raw = config.get("observers")
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ObserversError("'observers' must be a list")
    return tuple(parse_observer(item, f"observers[{i}]") for i, item in enumerate(raw))


def parse_observer(item: Any, where: str = "observers[]") -> Observer:
    """Parse one item: a bare role name, or a ``{role, triggers}`` map."""
    if isinstance(item, str):
        return Observer(role=_role(item, where), triggers=EMITTABLE_KINDS)
    if not isinstance(item, Mapping):
        raise ObserversError(
            f"{where}: must be a role name (string) or a mapping with 'role'; "
            f"got {type(item).__name__}"
        )
    stray = set(item) - {"role", "triggers"}
    if stray:
        raise ObserversError(f"{where}: unknown key(s) {sorted(stray)!r}")
    if "role" not in item:
        raise ObserversError(f"{where}: missing required field 'role'")
    role = _role(item["role"], where)
    if "triggers" not in item:
        # Absent means ALL (D2) — identical in meaning to the bare-string form.
        return Observer(role=role, triggers=EMITTABLE_KINDS)
    return Observer(role=role, triggers=_triggers(item["triggers"], where))


def _role(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise ObserversError(f"{where}.role must be a non-empty string")
    if not _ROLE_RE.match(value):
        raise ObserversError(f"{where}.role {value!r} must match {ROLE_PATTERN}")
    return value


def _triggers(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
        raise ObserversError(f"{where}.triggers must be a list of strings")
    if not value:
        # Explicitly empty is NOT absent (D2): absent means all, [] means nothing,
        # and a subscription to nothing that READS as a subscription is the exact
        # silent failure this change exists to remove.
        raise ObserversError(
            f"{where}.triggers is an empty list — an explicit subscription to nothing. "
            "Omit 'triggers' entirely to subscribe to every kind."
        )
    unknown = [t for t in value if t not in TRIGGER_KINDS]
    if unknown:
        raise ObserversError(
            f"{where}.triggers: unknown kind(s) {sorted(unknown)!r}; "
            f"known kinds are {list(TRIGGER_KINDS)}"
        )
    return tuple(value)


def unemittable(observers: Sequence[Observer]) -> tuple[str, ...]:
    """Declared kinds that no consumer can emit, for doctor to surface (D4/D5).

    Not an error — these still validate — but an operator-visible state, because a
    subscription that can never fire is indistinguishable from a working one.
    """
    return tuple(sorted({t for o in observers for t in o.triggers if t in PENDING_REMOVAL}))


def _main(argv: Sequence[str]) -> int:
    if len(argv) == 1 and argv[0] == "--triggers":
        print("\n".join(EMITTABLE_KINDS))
        return 0
    if len(argv) == 1 and argv[0] == "--triggers-declarable":
        print("\n".join(TRIGGER_KINDS))
        return 0
    usage = (
        "usage: python3 -m otaman_core.observers --triggers | --triggers-declarable\n"
        "  --triggers             kinds a consumer can emit (what absent 'triggers' means)\n"
        "  --triggers-declarable  kinds that validate, incl. any pending removal\n"
        "  -h/--help              print this and exit 0"
    )
    sys = __import__("sys")
    # An explicit --help is a SUCCESSFUL request, so it answers on stdout with 0.
    # Printing usage to stderr with 2 is the right answer to a mistyped flag and
    # the wrong one to "what are my options" -- a caller that checks the exit code
    # cannot tell the two apart. See the note in validate_message.main for the
    # fleet-wide form of this class.
    if any(a in ("-h", "--help") for a in argv):
        print(usage)
        return 0
    # Name what was refused. Printing usage alone leaves the operator to spot
    # their own typo by eye — cli #373 is the same requirement, and core's own
    # ratchet caught this one the moment that assertion became mandatory rather
    # than "names the flag OR prints usage".
    unknown = [a for a in argv if a.startswith("-") and a != "-"]
    if unknown:
        print(
            f"ERROR: unknown option(s) {', '.join(dict.fromkeys(unknown))}; "
            "this command accepts --triggers, --triggers-declarable or -h/--help",
            file=sys.stderr,
        )
    print(usage, file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover - CLI shim for shell consumers
    import sys

    sys.exit(_main(sys.argv[1:]))
