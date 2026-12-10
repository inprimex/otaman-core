"""Who may act on a change next — derived from the GATE, not from the stage.

human-attestation-integrity tasks 1.1, 1.2, and the core half of seam 3.1.

**The measured defect.** `human-attestation-integrity` itself sat at
``stage: authored`` for four hours while every surface reported
``next: cli-agent, core-agent, specs-agent``. The dispatch gate refuses at
``authored``, so none of those three could legally start — and the one party who
could unblock it, the human holding spec-approve, was named nowhere. The previous
derivation listed the ``@otaman-<repo>`` owners of unticked task lines
(cli ``lifecycle.py:_unticked_owners``), which is a statement about who the WORK
belongs to, not about who may act.

**Two rules, and the second is the one usually missed (design D1).**

1. Name the unblocking human when every agent-side transition is gate-refused and
   a human transition is available.
2. Never name a gate-refused party as next actor. A surface that says
   ``next: plugin-agent`` about work plugin-agent cannot legally start is wrong
   even when the human is also listed.

They are separate assertions on purpose: a fix that only ADDS the human still
leaves the lie in place, so :func:`derive_next_actor` reports the refused parties
separately rather than silently dropping them — a surface can say why they are
not next without claiming they are.

**Derived, not enumerated.** The rule is stated over gate outcomes, so a stage
nobody has met yet gets the right answer without being listed here. Writing it as
"at ``authored``, name the human" would have fixed exactly the three changes that
were stuck that evening; the platform has already paid for a stage-specific
ruling once, when ``ratify`` was offered where the human was the derived next
actor and a change needing ``spec-approve`` fell through a correctly-implemented
console.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from otaman_core.spec_lifecycle import (
    SpecPolicy,
    check_archive_gate,
    check_dispatch_gate,
    has_approval,
    is_research,
)

#: The party no agent can stand in for. Spelled once so a consumer does not invent
#: "the human", "a human" or "Roman" — seam 3.1 asserts the cli side reads this.
HUMAN = "human"

#: Which human act unblocks each gate's refusal. The derivation maps the GATE that
#: refused to the act that clears it; it does not map stages to actors. Adding a
#: gate to :data:`otaman_core.spec_lifecycle.GATES` without an entry here is a
#: KeyError at the one place that needs updating, rather than a silent fallthrough
#: to "assigned agents".
HUMAN_ACT_BY_GATE: dict[str, str] = {
    "dispatch": "spec-approve",
    "archive": "ratify",
    "merge": "ratify",
}


@dataclass(frozen=True)
class NextActor:
    """Who may act, who may not, and why.

    ``actors`` never contains a party in ``refused`` — that invariant is the whole
    of rule 2 and :meth:`__post_init__` enforces it, because the two were derived
    in one place precisely so they could not disagree.
    """

    actors: tuple[str, ...]
    reason: str
    act: str | None = None
    refused: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        overlap = sorted(set(self.actors) & set(self.refused))
        if overlap:
            raise ValueError(
                f"{overlap!r} named as next actor while gate-refused — rule 2 of "
                "design D1 forbids presenting a blocked party as next"
            )
        if not self.actors:
            raise ValueError("a next-actor derivation must name someone, or say nobody can act")

    @property
    def names_human(self) -> bool:
        return HUMAN in self.actors


def derive_next_actor(
    change: Mapping[str, Any],
    *,
    policy: SpecPolicy,
    candidates: Sequence[str],
    change_name: str,
    complete: bool = False,
    has_capability_delta: bool = True,
) -> NextActor:
    """Derive who may act next on *change*.

    *candidates* are the agents the work is assigned to — the answer the old
    derivation gave unconditionally. They are returned only when a gate actually
    permits them to proceed.

    *complete* says the change's tasks are all filed, which selects the archive
    gate as the operative one; otherwise the operative gate is dispatch.
    """
    gate_name, decision = _operative_gate(
        change, policy=policy, complete=complete, has_capability_delta=has_capability_delta
    )

    if decision.allowed:
        # The gate permits the assigned agents. They are genuinely next.
        return NextActor(
            actors=tuple(candidates) or (HUMAN,),
            reason=(
                f"{gate_name} gate allows" + (" (waived — see notices)" if decision.waived else "")
            ),
        )

    # Refused. The assigned agents cannot act; naming them would be rule 2's defect.
    act = HUMAN_ACT_BY_GATE[gate_name]
    return NextActor(
        actors=(HUMAN,),
        act=_act_phrase(act, change_name),
        refused=tuple(candidates),
        reason=(
            f"{gate_name} gate refuses: {'; '.join(decision.violations) or 'not permitted'} — "
            f"only {HUMAN} can clear it"
        ),
    )


def _operative_gate(
    change: Mapping[str, Any],
    *,
    policy: SpecPolicy,
    complete: bool,
    has_capability_delta: bool,
) -> tuple[str, Any]:
    """The gate standing between the assigned agents and progress."""
    if complete:
        return "archive", check_archive_gate(
            change, policy, has_capability_delta=has_capability_delta
        )
    return "dispatch", check_dispatch_gate(change, policy)


def _act_phrase(act: str, change_name: str) -> str:
    """The act as a surface can print it, including the verb a human would run."""
    if act == "ratify":
        return f"otaman ratify {change_name}"
    if act == "spec-approve":
        return f"spec-approve {change_name} (console, or otaman ratify)"
    return act


def human_can_unblock(change: Mapping[str, Any], *, complete: bool = False) -> bool:
    """Whether a human act exists that would clear the operative refusal.

    Research changes are gate-exempt, and a change already carrying ``approved_by``
    has had its human act performed — in neither case is the human the answer, and
    saying so would send an operator to a verb that changes nothing.
    """
    if is_research(change):
        return False
    if complete:
        return not has_approval(change)
    return True
