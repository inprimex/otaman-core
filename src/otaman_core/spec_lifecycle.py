"""Spec lifecycle enforcement substrate (spec-lifecycle-enforcement 1.1-1.4).

The core keystone of the spec lifecycle: the stage machine, the ``spec_policy``
config layer, the three local gates, and the ratify backend. The repo is the
source of truth — each change's ``.openspec.yaml`` carries ``stage:`` and
``approved_by:`` (D1); bus signals are derived notifications, never consulted as
truth. Everything here is a LOCAL check requiring zero CI or git-host
integration (D2/Q5): a tenant with no integrations keeps a fully working
lifecycle. CI, where configured, is an additional layer.

This module is the substrate ONLY (tasks 1.1-1.4). The surfaces that render it —
``otaman spec status``, the doctor section, the ``otaman ratify`` verb, the CI
gate template — live in otaman-cli (2.x) and otaman-plugin (3.x) and consume the
shapes defined here. Everything is CE-runnable and configurable via
``spec_policy``; EE-only extras (an OPA/Rego engine) are a separate, optional
layer (D8).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from otaman_core.human_roster import HumanRosterEntry
from otaman_core.outcome_link import outcome_lacks, outcome_ref, read_outcomes, register_files

# ---------------------------------------------------------------------------
# 1.1 — Stage model

#: The lifecycle stages, in forward order (D1 / spec delta).
STAGES: tuple[str, ...] = (
    "pre-proposal",
    "proposed",
    "approved",
    "authored",
    "spec-approved",
    "dispatched",
    "implemented",
    "verified",
    "archived",
)

#: Stages exempt from every gate — research produces solutions, dispatches
#: nothing (Q9 sub-ruling). A ``skip_specs``/``research`` flag also exempts.
RESEARCH_STAGES: frozenset[str] = frozenset({"pre-proposal"})

#: The HITL review stage a change must reach before dispatch (D5).
SPEC_APPROVED_STAGE = "spec-approved"

#: The roster hat that mints ``spec-approved`` (D5 / Q8); absent, the default
#: human approver stands in (reuses hitl-default-approver).
CTO_ROLE = "cto"


class SpecLifecycleError(ValueError):
    """Raised on an invalid stage, transition, or ratify call."""


def stage_index(stage: str) -> int:
    """The ordinal of ``stage`` in :data:`STAGES`; raises on an unknown stage."""
    try:
        return STAGES.index(stage)
    except ValueError:
        raise SpecLifecycleError(f"unknown stage: {stage!r}") from None


def is_forward_transition(frm: str, to: str) -> bool:
    """Whether ``to`` is a strictly later stage than ``frm`` (forward progress)."""
    return stage_index(to) > stage_index(frm)


def next_stage(stage: str) -> str | None:
    """The immediately following stage, or ``None`` at ``archived``."""
    i = stage_index(stage)
    return STAGES[i + 1] if i + 1 < len(STAGES) else None


def is_research(change: Mapping[str, Any]) -> bool:
    """Whether a change is research-stage / spec-exempt.

    True when its ``stage`` is in :data:`RESEARCH_STAGES` or it carries a truthy
    ``skip_specs``/``research`` flag. Research changes dispatch nothing and are
    exempt from every gate.
    """
    if change.get("stage") in RESEARCH_STAGES:
        return True
    return bool(change.get("skip_specs") or change.get("research"))


def spec_approved_reached(change: Mapping[str, Any]) -> bool:
    """Whether the change's stage is at or past ``spec-approved`` (D5)."""
    stage = change.get("stage")
    if not isinstance(stage, str) or stage not in STAGES:
        return False
    return stage_index(stage) >= stage_index(SPEC_APPROVED_STAGE)


def has_approval(change: Mapping[str, Any]) -> bool:
    """Whether the change carries a non-empty ``approved_by`` (D1).

    ``approved_by`` is the spec-approve field: written only by the v-act when a change
    reaches ``spec-approved`` (scoped-fields ruling 2026-09-30). Authorization to
    *author* lives in :func:`has_scr_approval` (``scr_approved_by``) instead.
    """
    approved_by = change.get("approved_by")
    return isinstance(approved_by, str) and bool(approved_by.strip())


def has_scr_approval(change: Mapping[str, Any]) -> bool:
    """Whether the change carries a non-empty ``scr_approved_by`` (scoped-fields ruling).

    ``scr_approved_by`` records the SCR-time authorization to AUTHOR — the honored
    field while a change is below ``spec-approved``. Distinct from ``approved_by``
    (the spec-approve attestation); each lifecycle phase has exactly one honored
    field, which is what lets the merge gate accept an authoring merge without
    mistaking it for a spec-approval.
    """
    scr = change.get("scr_approved_by")
    return isinstance(scr, str) and bool(scr.strip())


def amendment_reenters_review(*, touches_capability_delta: bool, is_research_change: bool) -> bool:
    """Whether an amendment must re-enter ``spec-approved`` review (D5 / Q9).

    Only amendments that touch capability deltas re-enter; design-note-only
    amendments do not, and research-stage changes are always exempt.
    """
    if is_research_change:
        return False
    return touches_capability_delta


# ---------------------------------------------------------------------------
# .openspec.yaml read / write (repo is truth, D1)


def _load_yaml(path: Path) -> dict[str, Any]:
    import yaml  # local import keeps the module yaml-optional at import time

    if not path.is_file():
        return {}
    # libyaml (CSafeLoader) where the C extension is present, else pure-Python
    # SafeLoader — same safe semantics, ~11x faster. read_openspec is called
    # ~136x per console-Home render (cli #164), so the C loader turns a ~2.1s
    # render into ~0.2s; the getattr fallback keeps yaml-only wheels working.
    loader = getattr(yaml, "CSafeLoader", None) or yaml.SafeLoader
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=loader)
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def read_openspec(path: Path) -> dict[str, Any]:
    """Read a change's ``.openspec.yaml`` into a mapping (``{}`` if absent/bad)."""
    return _load_yaml(path)


def read_stage(path: Path) -> str | None:
    """The ``stage:`` recorded in a change's ``.openspec.yaml`` (repo is truth)."""
    stage = read_openspec(path).get("stage")
    return stage if isinstance(stage, str) and stage else None


def openspec_is_unreadable(path: Path) -> bool:
    """True when ``.openspec.yaml`` EXISTS but does not parse to a mapping.

    The distinction :func:`read_openspec` erases: it returns ``{}`` for both an
    absent file and an unparseable one, and the two mean opposite things to a gate.
    An **absent** file means no gate is declared — there is nothing to verify. An
    **unparseable** file means a gate IS declared and could not be read, which must
    fail CLOSED, not open (nss clause 2: an unperformed check never renders OK). A
    warn/self-waive policy cannot downgrade an inability-to-verify into a pass.

    Introduced for the dispatch-gate-fails-open defect (sghc, 2026-09-30): an
    unquoted colon in a change's ``.openspec.yaml`` raised a parse error that the
    dispatch consult swallowed, and five task-assignments went out for a change
    still at ``stage: authored``. An empty file (parses to ``None``) is NOT
    unreadable — it flows through the normal stage check as a change with no stage.
    """
    import yaml  # local import keeps the module yaml-optional at import time

    if not path.is_file():
        return False
    loader = getattr(yaml, "CSafeLoader", None) or yaml.SafeLoader
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=loader)
    except (OSError, yaml.YAMLError):
        return True
    return data is not None and not isinstance(data, dict)


def set_stage(path: Path, stage: str) -> None:
    """Write ``stage:`` into ``.openspec.yaml`` in place, preserving other keys.

    Validates the stage against :data:`STAGES`. Round-trips through PyYAML with
    key order preserved (``sort_keys=False``); atomic replace. Comments are not
    preserved — ``.openspec.yaml`` is machine-owned key/value metadata.
    """
    if stage not in STAGES:
        raise SpecLifecycleError(f"unknown stage: {stage!r}")
    _rewrite_yaml_key(path, "stage", stage)


def _rewrite_yaml_key(path: Path, key: str, value: Any) -> None:
    """Set ``key: value`` in a YAML file, preserving the rest; atomic replace."""
    import os

    import yaml

    data = _load_yaml(path)
    data[key] = value
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# spec-approved approver resolution (D5)


def resolve_spec_approver(
    roster: list[HumanRosterEntry],
    otaman_human: str | None,
) -> HumanRosterEntry | None:
    """Resolve who may mint ``spec-approved`` for an ``OTAMAN_HUMAN`` identity.

    The resolved roster human must hold the :data:`CTO_ROLE` hat OR the
    :data:`~otaman_core.human_roster.APPROVER_ROLE` (the default human approver
    stands in when no cto exists — founder-mode, D5/Q8). Returns the entry, or
    ``None`` when the identity does not resolve to an eligible approver.
    """
    from otaman_core.human_roster import APPROVER_ROLE, resolve_roster_human

    entry = resolve_roster_human(roster, otaman_human)
    if entry is None:
        return None
    if CTO_ROLE in entry.roles or APPROVER_ROLE in entry.roles:
        return entry
    return None


def has_cto(roster: Iterable[HumanRosterEntry]) -> bool:
    """Whether any roster entry holds the :data:`CTO_ROLE` hat."""
    return any(CTO_ROLE in e.roles for e in roster)


# ---------------------------------------------------------------------------
# 1.2 — spec_policy config layer

#: Valid ``spec_policy.enforcement`` modes (D2/Q2). ``self-waive`` is an explicit
#: platform.yaml opt-in, never implicit.
ENFORCEMENT_MODES: tuple[str, ...] = ("block", "warn", "self-waive")
DEFAULT_ENFORCEMENT = "warn"  # tenant default; our program sets ``block``

#: Valid ``spec_policy.process.level`` values, lightest first (D7 / JTBD-109).
PROCESS_LEVELS: tuple[str, ...] = ("spec-first", "solutions", "outcomes", "verified")
DEFAULT_LEVEL = "spec-first"  # L1 — the mandatory spec gate + ONE approver hat

#: Valid ``delivery`` modes (console-lifecycle-actions D3). ``hitl`` needs a human
#: acceptance stop; ``auto`` skips only that stop (auto-archive stays gate-gated).
DELIVERY_MODES: tuple[str, ...] = ("hitl", "auto")
DEFAULT_DELIVERY = "hitl"  # absent delivery = hitl (a change needs acceptance by default)


@dataclass(frozen=True)
class SpecPolicy:
    """A resolved ``spec_policy`` block (D2/D6/D7).

    Defaults are L1 (``spec-first``) with ``warn`` enforcement — the lightest
    conforming policy. ``process_level`` never gets heavier at L1; higher levels
    only ADD requirements (the levels-only-ADD invariant). ``delivery_default``
    is the program-wide fallback delivery mode (console-lifecycle-actions D3).
    """

    mandatory_proposal: bool = True
    approvers: tuple[str, ...] = ("approver",)
    ratifiers: tuple[str, ...] = ("approver",)
    unapproved_stages: tuple[str, ...] = ("pre-proposal",)
    enforcement: str = DEFAULT_ENFORCEMENT
    process_level: str = DEFAULT_LEVEL
    delivery_default: str = DEFAULT_DELIVERY


def _as_str_tuple(value: Any, default: tuple[str, ...]) -> tuple[str, ...]:
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return tuple(value)
    return default


def parse_spec_policy(block: Any) -> SpecPolicy:
    """Parse a ``spec_policy:`` mapping into :class:`SpecPolicy`.

    Lenient: an absent block yields L1 defaults; invalid enum values
    (``enforcement``, ``process.level``) fall back to their defaults rather than
    raising (a surface flags them loudly). ``process.level`` reads the nested
    ``process: {level: …}`` shape (D7).
    """
    if not isinstance(block, Mapping):
        return SpecPolicy()

    enforcement = block.get("enforcement")
    if enforcement not in ENFORCEMENT_MODES:
        enforcement = DEFAULT_ENFORCEMENT

    process = block.get("process")
    level = process.get("level") if isinstance(process, Mapping) else None
    if level not in PROCESS_LEVELS:
        level = DEFAULT_LEVEL

    delivery_default = block.get("delivery_default")
    if delivery_default not in DELIVERY_MODES:
        delivery_default = DEFAULT_DELIVERY

    return SpecPolicy(
        mandatory_proposal=bool(block.get("mandatory_proposal", True)),
        approvers=_as_str_tuple(block.get("approvers"), ("approver",)),
        ratifiers=_as_str_tuple(block.get("ratifiers"), ("approver",)),
        unapproved_stages=_as_str_tuple(block.get("unapproved_stages"), ("pre-proposal",)),
        enforcement=enforcement,
        process_level=level,
        delivery_default=delivery_default,
    )


def resolve_spec_policy(
    org_block: Any = None,
    program_block: Any = None,
) -> SpecPolicy:
    """Resolve the effective ``spec_policy`` with org-default / program-override.

    Per-key: the program value wins where present, else the org value, else the
    L1 default (the credential-access cascade precedent, Q5). A program that sets
    nothing inherits the org policy; a program that sets only ``enforcement``
    overrides just that key.
    """
    merged: dict[str, Any] = {}
    for block in (org_block, program_block):
        if isinstance(block, Mapping):
            for k, v in block.items():
                if v is not None:
                    merged[k] = v
    # Nested process.level: program.process overrides org.process per-key too.
    org_proc = org_block.get("process") if isinstance(org_block, Mapping) else None
    prog_proc = program_block.get("process") if isinstance(program_block, Mapping) else None
    proc: dict[str, Any] = {}
    for p in (org_proc, prog_proc):
        if isinstance(p, Mapping):
            proc.update({k: v for k, v in p.items() if v is not None})
    if proc:
        merged["process"] = proc
    return parse_spec_policy(merged)


def solutions_stage_required(
    policy: SpecPolicy,
    *,
    impact_ge_l: bool = False,
    estimate_medium_plus: bool = False,
    multi_repo: bool = False,
) -> bool:
    """Whether the solutions stage is required for a change (R1 scale-adaptive).

    At ``spec-first`` (L1) the solutions stage is NEVER required — L1 never gets
    heavier. At ``solutions`` and above the stage is ADDED, but only when the
    scale triggers fire: impact ≥ L, a Medium+ estimate, or multi-repo scope (D7
    R1). None firing means even a higher-level program skips it for a small
    single-repo change.
    """
    if policy.process_level == "spec-first":
        return False
    return impact_ge_l or estimate_medium_plus or multi_repo


# ---------------------------------------------------------------------------
# 1.3 — the three local gates (D2/D6)

GATES: tuple[str, ...] = ("merge", "dispatch", "archive")


@dataclass(frozen=True)
class GateDecision:
    """The outcome of a lifecycle gate check (values-free, render-agnostic).

    ``allowed`` is whether the operation proceeds. ``waived`` is True when it
    proceeds DESPITE violations (``warn`` or ``self-waive``) — the surface prints
    ``notices`` in that case (self-waive must be visible, never silent). ``mode``
    echoes the enforcement mode that produced the decision.
    """

    gate: str
    allowed: bool
    mode: str
    waived: bool = False
    violations: tuple[str, ...] = ()
    notices: tuple[str, ...] = ()


def _decide(gate: str, policy: SpecPolicy, violations: list[str]) -> GateDecision:
    """Apply the enforcement mode to a list of violations."""
    mode = policy.enforcement
    if not violations:
        return GateDecision(gate=gate, allowed=True, mode=mode)
    if mode == "block":
        return GateDecision(gate=gate, allowed=False, mode=mode, violations=tuple(violations))
    # warn | self-waive both proceed, loudly
    prefix = "self-waive" if mode == "self-waive" else "proceeding despite"
    notices = tuple(f"{prefix}: {v}" for v in violations)
    return GateDecision(
        gate=gate,
        allowed=True,
        mode=mode,
        waived=True,
        violations=tuple(violations),
        notices=notices,
    )


#: The first stage at which a change must carry its outcome id.
OUTCOME_REQUIRED_STAGE = "authored"


@dataclass(frozen=True)
class OutcomeCheck:
    """What the outcome-link check says about one change.

    ``status``: ``skipped`` (the check does not apply), ``ok``, ``missing``,
    ``unknown`` (an id the register does not hold), ``not-ready`` or
    ``not-checked``. Only ``missing`` and ``unknown`` refuse (:attr:`refuses`).
    """

    status: str
    message: str = ""
    outcome_id: str | None = None
    disagreement: str | None = None

    @property
    def refuses(self) -> bool:
        return self.status in ("missing", "unknown")

    @property
    def notices(self) -> tuple[str, ...]:
        """What a surface reports without refusing."""
        said = (self.message,) if self.status in ("not-ready", "not-checked") else ()
        return (*said, self.disagreement) if self.disagreement else said


def check_outcome_link(
    change: Mapping[str, Any],
    *,
    program_root: Path | None = None,
    jtbd_enabled: bool = False,
) -> OutcomeCheck:
    """The outcome link of *change*, as the gates and ``doctor`` see it.

    With *program_root* (the otaman folder) the program decides: the check applies
    when it declares an outcome register. Without it, only *jtbd_enabled* turns the
    check on (a CI job that has no program), and the register is not checked.
    Research changes and changes before ``authored`` are skipped.
    """
    stage = change.get("stage")
    if is_research(change) or stage not in STAGES:
        return OutcomeCheck("skipped")
    if stage_index(str(stage)) < stage_index(OUTCOME_REQUIRED_STAGE):
        return OutcomeCheck("skipped")
    files: list[Path] | None = None
    unlocated = ""
    if program_root is not None:
        try:
            files = register_files(Path(program_root))
        except Exception as exc:  # noqa: BLE001 - say it was not checked
            unlocated = f"{type(exc).__name__}: {exc}"
        else:
            if files is None:
                return OutcomeCheck("skipped")  # no register: the program is untaxed
    elif not jtbd_enabled:
        return OutcomeCheck("skipped")

    ref = outcome_ref(change)

    def result(status: str, message: str = "") -> OutcomeCheck:
        return OutcomeCheck(status, message, ref.outcome_id, ref.disagreement)

    if unlocated and not jtbd_enabled:
        # platform.yaml or the register's place is unreadable: whether the program
        # has a register is unknown, so nothing is refused on it
        return result("not-checked", f"outcome link not checked: {unlocated}")
    if ref.outcome_id is None:
        return result(
            "missing",
            "missing outcome-id (required from stage authored on in a program "
            "with an outcome register)",
        )
    if files is None:
        why = unlocated or "no register here"
        return result("not-checked", f"outcome {ref.outcome_id!r}: register not checked ({why})")
    records, problems = read_outcomes(files)
    found = [r for r in records if str(r.get("id", "")) == ref.outcome_id]
    if not found:
        if problems:
            return result(
                "not-checked",
                f"outcome {ref.outcome_id!r}: register not checked ({'; '.join(problems)})",
            )
        return result("unknown", f"outcome-id {ref.outcome_id!r} is not in the outcome register")
    lacks = [outcome_lacks(r) for r in found]
    if all(lacks):  # any one record that satisfies the link is enough
        return result("not-ready", f"outcome {ref.outcome_id!r} {lacks[0]}")
    return result("ok")


def _with_outcome(
    gate: str,
    policy: SpecPolicy,
    violations: list[str],
    change: Mapping[str, Any],
    *,
    program_root: Path | None,
    jtbd_enabled: bool,
    outcome_ok: bool | None = None,
) -> GateDecision:
    check = check_outcome_link(change, program_root=program_root, jtbd_enabled=jtbd_enabled)
    if check.refuses:
        violations = [*violations, check.message]
    elif program_root is None and outcome_ok is False and check.status != "skipped":
        # a caller without a program that looked the outcome up itself
        violations = [
            *violations,
            f"outcome {check.outcome_id!r} is not Approved with a chosen solution",
        ]
    decision = _decide(gate, policy, violations)
    return replace(decision, notices=(*decision.notices, *check.notices))


def check_merge_gate(
    change: Mapping[str, Any],
    policy: SpecPolicy,
    *,
    has_capability_delta: bool = True,
    jtbd_enabled: bool = False,
    outcome_ok: bool | None = None,
    program_root: Path | None = None,
) -> GateDecision:
    """Merge-path gate: a delta-bearing change needs the HONORED field for its phase.

    Research-stage and delta-free changes pass unconditionally. Otherwise each
    lifecycle phase has exactly ONE honored field (scoped-fields ruling 2026-09-30,
    authored-arm amendment 2026-10-01):

    - **below spec-approved** (authoring): ``scr_approved_by`` — the SCR-time
      authorization to author covers landing authored artifacts. An authored change
      has no ``approved_by`` BY DESIGN, so requiring it here wrongly refused authoring
      merges (the regression this arm fixes).
    - **at/after spec-approved**: ``approved_by`` — the spec-approve attestation.

    So merge acceptance = (stage < spec-approved AND ``scr_approved_by``) OR
    (stage >= spec-approved AND ``approved_by``). The outcome link is checked too
    (:func:`check_outcome_link`); pass *program_root* and the program decides.

    The two DISAGREEMENT directions are data-integrity faults, not normal states, so
    they refuse HARD regardless of enforcement mode (nss — never silently reconciled):
    ``approved_by`` present while the stage is still below spec-approved (the
    mislabeled-field case), and the stage at/after spec-approved with ``approved_by``
    MISSING (stage advanced without attestation). The honored field simply absent for
    the phase is the normal not-yet-authorized state — the enforcement mode decides.
    """
    if is_research(change):
        return GateDecision(gate="merge", allowed=True, mode=policy.enforcement)
    if not has_capability_delta:
        # no approval to honor, but the outcome link is asked of any non-research change
        return _with_outcome(
            "merge",
            policy,
            [],
            change,
            program_root=program_root,
            jtbd_enabled=jtbd_enabled,
            outcome_ok=outcome_ok,
        )
    approval_present = has_approval(change)
    stage_ok = spec_approved_reached(change)

    def _hard_refuse(detail: str) -> GateDecision:
        return GateDecision(
            gate="merge", allowed=False, mode=policy.enforcement, violations=(detail,)
        )

    violations: list[str] = []
    if stage_ok:
        # phase 2: approved_by is the honored field; its absence is a disagreement
        # (stage advanced without attestation), not a normal in-progress state.
        if not approval_present:
            return _hard_refuse(
                f"merge signals disagree — stage={change.get('stage')!r} is at/after "
                "spec-approved but approved_by is MISSING (stage advanced without "
                "attestation); the spec-approve act must stamp approved_by"
            )
    else:
        # phase 1 (authoring): scr_approved_by is the honored field. approved_by set
        # this early is the mislabeled-field disagreement.
        if approval_present:
            return _hard_refuse(
                f"merge signals disagree — approved_by={change.get('approved_by')!r} is "
                f"set but stage={change.get('stage')!r} is before spec-approved; "
                "approved_by is written only by the spec-approve act"
            )
        if not has_scr_approval(change):
            violations.append(
                "not authorized to merge (authoring needs scr_approved_by; "
                "spec-approved needs approved_by)"
            )
    return _with_outcome(
        "merge",
        policy,
        violations,
        change,
        program_root=program_root,
        jtbd_enabled=jtbd_enabled,
        outcome_ok=outcome_ok,
    )


#: The surfaces a human attestation can be made through (task 1.4). Exposed as a
#: CORE constant so cli does not spell them locally — seam 3.1 asserts the cli side
#: reads these rather than its own copy.
#:
#: ``console`` is the interactive TUI (``otaman -i``); ``cli`` is a terminal verb
#: (``otaman ratify``, ``otaman approve``).
ATTESTATION_SURFACES: tuple[str, ...] = ("console", "cli")

#: The canonical way a surface is recorded inside ``approved_by``: ``via <surface>``.
SURFACE_MARKER = "via"

#: Legacy spellings measured in this program's live records, mapped to the canonical
#: surface. See :func:`attestation_surface` for why these are normalised rather
#: than rejected.
_LEGACY_SURFACE_SPELLINGS: dict[str, str] = {
    "otaman -i": "console",
    "console": "console",
    "otaman approve on the terminal": "cli",
    "otaman approve": "cli",
    "otaman ratify": "cli",
    "cli": "cli",
    "terminal": "cli",
}


def attestation_surface(approved_by: Any) -> str | None:
    """Which surface made this attestation, or ``None`` if it does not say.

    **D3 ruled here, as the design delegated it to core (task 1.3).** The shape is a
    STRING carrying a ``via <surface>`` token, not a structured ``surface:`` field
    inside ``approved_by``. Three reasons, in the order that decided it:

    1. **The data already does this.** Measured across this program's change
       records: 84 carry an ``approved_by``, and 62 of those ALREADY name a surface
       inside it — in five spellings (``via otaman -i`` x32, ``confirmed via
       otaman -i`` x12, ``confirmed in otaman -i`` x3, ``via otaman approve on the
       terminal``, ``via console``). "Commit record only" would have discarded a
       fact that is already recorded, and would have contradicted live practice.
    2. **The field is parsed as a string by every gate.** :func:`has_approval`
       requires ``isinstance(str)``, and :func:`_ratifier_from_marker` already
       parses a ``ratified: <who> — <reason>`` convention out of it. Making the
       value a mapping is a format change against every reader, for a fact the
       string can carry.
    3. **Distinguishability was the requirement, not structure.** Canon fixes that a
       reader can tell a console approval from a CLI one. Five prose spellings do
       not satisfy that mechanically; one token does.

    Legacy spellings are NORMALISED rather than refused, because the 62 existing
    records are history — refusing them would make a correct past attestation read
    as malformed, and the gates would start failing on records nobody can rewrite.
    An unrecognised surface yields ``None`` ("does not say"), never a guess.
    """
    if not isinstance(approved_by, str):
        return None
    text = approved_by.strip().lower()
    for phrase, surface in sorted(_LEGACY_SURFACE_SPELLINGS.items(), key=lambda kv: -len(kv[0])):
        if phrase in text:
            return surface
    return None


def format_attestation(who: str, *, surface: str, at: str) -> str:
    """Render an ``approved_by`` value naming who, when, and through which surface.

    The one writer for the canonical form, so no caller composes the string and no
    caller may record a surface it did not use (canon's second clause): an unknown
    surface is refused here rather than written and discovered later.
    """
    if surface not in ATTESTATION_SURFACES:
        raise SpecLifecycleError(
            f"unknown attestation surface {surface!r}; known surfaces are "
            f"{list(ATTESTATION_SURFACES)}"
        )
    if not who or not who.strip():
        raise SpecLifecycleError("an attestation must name who made it")
    return f"{who.strip()} (spec-approved {at}, {SURFACE_MARKER} {surface})"


def _ratifier_from_marker(approved_by: Any) -> str | None:
    """Extract the ratifier from an ``approved_by`` ratified marker, or ``None``.

    :func:`apply_ratification` writes ``approved_by`` as ``"ratified: <who> — <reason>"``.
    When ``ratified_by`` is absent (e.g. a record the cli ratify path wrote), the
    ratifier is still recoverable from that marker so the dispatch gate names the
    real human instead of "the ratifier" (ratify-spec-approve-split gate 2.1).
    """
    if not isinstance(approved_by, str):
        return None
    text = approved_by.strip()
    if not text.lower().startswith("ratified:"):
        return None
    rest = text.split(":", 1)[1]
    # the reason follows an em-dash or " - "; keep only the identity before it
    who = re.split(r"\s—\s|\s-\s", rest, maxsplit=1)[0].strip()
    return who or None


def check_dispatch_gate(
    change: Mapping[str, Any],
    policy: SpecPolicy,
    *,
    jtbd_enabled: bool = False,
    program_root: Path | None = None,
) -> GateDecision:
    """Dispatch-time gate: refuse dispatch before ``spec-approved`` (D5).

    Research-stage changes are exempt (they dispatch nothing). Any other change
    must have reached the ``spec-approved`` stage; absent it, the mode decides.
    """
    if is_research(change):
        return GateDecision(gate="dispatch", allowed=True, mode=policy.enforcement)
    violations: list[str] = []
    if not spec_approved_reached(change):
        if change.get("ratified") is True:
            # A human attestation EXISTS — name it, don't call it absent (1.2).
            # The ratifier is in ratified_by, or parseable from the approved_by
            # marker ("ratified: <who> — <reason>") on records the cli wrote
            # without the field (gate 2.1 finding). The change NAME, when the
            # caller puts it on the record, is used verbatim; cli interpolates it
            # at the render site otherwise (check_dispatch_gate has only the record).
            who = (
                change.get("ratified_by")
                or _ratifier_from_marker(change.get("approved_by"))
                or "the ratifier"
            )
            when = change.get("ratified_at") or "an earlier time"
            name = change.get("change") or change.get("name") or "<change>"
            violations.append(
                f"ratified by {who} at {when} but never advanced to spec-approved — "
                f"run `otaman spec approve {name}`"
            )
        else:
            violations.append("not spec-approved (authored artifacts lack a HITL approval)")
    return _with_outcome(
        "dispatch",
        policy,
        violations,
        change,
        program_root=program_root,
        jtbd_enabled=jtbd_enabled,
    )


def check_dispatch_gate_at(
    path: Path,
    policy: SpecPolicy,
    *,
    jtbd_enabled: bool = False,
    program_root: Path | None = None,
) -> GateDecision:
    """Dispatch gate that reads the change's ``.openspec.yaml`` from *path* itself.

    The parsed-mapping form (:func:`check_dispatch_gate`) cannot tell an absent
    ``.openspec.yaml`` from an unparseable one — both arrive as ``{}`` — so a
    consult that reads the file and swallows a parse error fails OPEN (the sghc
    incident: five assignments dispatched for a ``stage: authored`` change). This
    entry owns that distinction so every consult inherits the same fail-closed
    behavior instead of re-deriving it in a local ``try/except``:

    - file ABSENT -> no gate is declared -> allow (nothing to verify);
    - file present but UNPARSEABLE -> a gate IS declared and could not be read ->
      HARD refuse (``allowed=False``) **regardless of enforcement mode** — an
      inability to verify is not a policy violation that ``warn``/``self-waive``
      may downgrade (nss clause 2);
    - otherwise defer to :func:`check_dispatch_gate` on the parsed change.
    """
    if not path.is_file():
        return GateDecision(gate="dispatch", allowed=True, mode=policy.enforcement)
    if openspec_is_unreadable(path):
        return GateDecision(
            gate="dispatch",
            allowed=False,
            mode=policy.enforcement,
            violations=(
                "cannot verify stage — .openspec.yaml is present but does not parse; "
                "refusing dispatch (fail closed)",
            ),
        )
    return check_dispatch_gate(
        read_openspec(path), policy, jtbd_enabled=jtbd_enabled, program_root=program_root
    )


def check_archive_gate(
    change: Mapping[str, Any],
    policy: SpecPolicy,
    *,
    has_capability_delta: bool = True,
    jtbd_enabled: bool = False,
    program_root: Path | None = None,
) -> GateDecision:
    """Archive-time gate: a delta-bearing change must have been approved (D2/Q6).

    Prevents archiving an unapproved reversed-lifecycle change. Research-stage
    and delta-free changes pass. Otherwise ``approved_by`` must be present.
    """
    if is_research(change):
        return GateDecision(gate="archive", allowed=True, mode=policy.enforcement)
    violations: list[str] = []
    if has_capability_delta and not has_approval(change):
        violations.append("archiving an unapproved change (approved_by missing)")
    return _with_outcome(
        "archive",
        policy,
        violations,
        change,
        program_root=program_root,
        jtbd_enabled=jtbd_enabled,
    )


# ---------------------------------------------------------------------------
# 1.4 — ratify backend (D4)


@dataclass(frozen=True)
class Ratification:
    """A loud, human-only, audited ratification of pre-approval work (D4).

    Distinct from a propose: the audit trail shows ``ratified: true`` and a
    mandatory ``reason``. ``at`` is a caller-supplied ISO timestamp (injected for
    testing / determinism). Minting one moves the change to ``approved``.
    """

    change: str
    by: str
    reason: str
    at: str
    ratified: bool = True


def ratify(change: str, *, by: str, reason: str, at: str) -> Ratification:
    """Mint a ratification for ``change`` — human-only, mandatory reason (D4).

    ``by`` is the human identity performing the ratification (the HUMAN-DECISION
    tier is enforced by the calling verb, not here); ``reason`` must be non-empty.
    Raises :class:`SpecLifecycleError` otherwise. The returned record's
    ``ratified`` marker keeps it distinct from a propose in the audit trail.
    """
    if not (by and by.strip()):
        raise SpecLifecycleError("ratify is human-only: a 'by' identity is required")
    if not (reason and reason.strip()):
        raise SpecLifecycleError("ratify requires a reason")
    return Ratification(change=change, by=by.strip(), reason=reason.strip(), at=at, ratified=True)


def apply_ratification(change_dict: dict[str, Any], ratification: Ratification) -> dict[str, Any]:
    """Return ``change_dict`` updated with the ratified approval, stage MONOTONIC.

    The resulting stage is ``max(current, "approved")`` by :data:`STAGES` index —
    ratification is a floor at ``approved`` and NEVER moves the stage backward
    (ratify-spec-approve-split 1.1). Re-ratifying a ``spec-approved`` (or later)
    change keeps its stage; ratifying a change at/below ``approved`` sets
    ``approved``. Advancing an ``authored`` change to ``spec-approved`` is a
    SEPARATE, approver-hat action (:func:`apply_spec_approved`, driven by the
    cli ratify/approve verbs), not this function.

    Records ``ratified: true`` plus ``ratified_by`` / ``ratified_at`` (so the
    dispatch gate can name the attestation) and an ``approved_by`` ratified
    marker. Pure: returns a new dict, does not mutate the input.
    """
    out = dict(change_dict)
    current = out.get("stage")
    floor = "approved"
    if (
        isinstance(current, str)
        and current in STAGES
        and stage_index(current) >= stage_index(floor)
    ):
        target = current  # already at/past approved — never demote
    else:
        target = floor
    out["stage"] = target
    out["ratified"] = True
    out["ratified_by"] = ratification.by
    out["ratified_at"] = ratification.at
    out["approved_by"] = f"ratified: {ratification.by} — {ratification.reason}"
    return out


def ratifications_in_month(
    ratifications: Iterable[Ratification],
    *,
    year: int,
    month: int,
) -> int:
    """Count ratifications minted in a given month — the doctor health signal (D4).

    Matches on the ``YYYY-MM`` prefix of each record's ISO ``at`` timestamp. A
    rising month-over-month count is a process-health alarm; the doctor SECTION
    that renders it lives in cli, this is the backend count.
    """
    prefix = f"{year:04d}-{month:02d}"
    return sum(1 for r in ratifications if isinstance(r.at, str) and r.at.startswith(prefix))


# ---------------------------------------------------------------------------
# spec-approved transition validation (interactive-human-console 2.2)


@dataclass(frozen=True)
class TransitionValidation:
    """The verdict on a proposed ``authored → spec-approved`` transition.

    ``valid`` is whether the console may mint the stage; ``reasons`` names every
    failure when it may not. Values-free — identities/stages only.
    """

    valid: bool
    reasons: tuple[str, ...] = ()


def validate_spec_approved_transition(
    change: Mapping[str, Any],
    *,
    approver: HumanRosterEntry | None,
) -> TransitionValidation:
    """Validate a proposed ``authored → spec-approved`` transition (IHC 2.2 / D5).

    The console (IHC iteration 2) mints the stage; core validates it here. The
    transition is legitimate only when: the change is currently at ``authored``
    (the sole legal predecessor), an eligible spec-approver resolved (the ``cto``
    hat else the default approver — pass the result of
    :func:`resolve_spec_approver`), and the change is not research (research
    dispatches nothing, so it never enters ``spec-approved``). Whether an
    amendment needs this transition at all is a separate question —
    :func:`amendment_reenters_review` — decided before minting.
    """
    reasons: list[str] = []
    if is_research(change):
        reasons.append("research change never enters spec-approved (it dispatches nothing)")
    stage = change.get("stage")
    if stage != "authored":
        reasons.append(f"spec-approved requires the current stage to be 'authored'; got {stage!r}")
    if approver is None:
        reasons.append("no eligible spec-approver (cto hat or the default human approver required)")
    return TransitionValidation(valid=not reasons, reasons=tuple(reasons))


def apply_spec_approved(
    change_dict: dict[str, Any],
    approver: HumanRosterEntry,
    *,
    attested_at: str | None = None,
    surface: str | None = None,
) -> dict[str, Any]:
    """Return ``change_dict`` advanced to ``spec-approved`` with the approver recorded.

    The symmetric writer to :func:`validate_spec_approved_transition`, and the ONE
    writer of every field the spec-approve act owns (cli's seam ask 20261001T124651):
    sets ``stage: spec-approved``, the ``spec_approved_by`` marker, AND ``approved_by``
    — the gate-honored attestation (:func:`has_approval` / the merge gate's phase-2
    arm read ``approved_by``, not ``spec_approved_by``). Homing the ``approved_by``
    FORMAT here means the caller passes inputs (the approver + an optional
    ``attested_at`` timestamp) rather than composing a string the gate later parses —
    no format drift between the writer and the reader.

    Pure — returns a new dict, does not mutate the input, records the identity only,
    never artifact content. ``attested_at`` is a caller-supplied timestamp (core keeps
    no clock); omitted, the marker simply carries no time.

    **``surface`` — and the lie it replaces.** This writer hardcoded
    ``via otaman -i`` for every approval, so an approval made with
    ``otaman spec approve`` on the terminal recorded the CONSOLE. Found by cli-agent
    (20261210T210034) reading core rather than the task list: no task text pointed
    at this line, and their 2.1 named only the commit-message half in their own
    repo. It is the exact falsehood human-attestation-integrity exists to remove,
    sitting in the function whose own docstring claims to be the one writer.

    Worse, core #146 added :func:`format_attestation` WITH a surface parameter and
    left this writer hardcoding — so for one commit there were two writers, which
    design D2 forbids by name. Parameterising here is D2's own remedy: one writer,
    the invoking surface passed in.

    ``surface`` is optional so a caller that has not yet been migrated records NO
    surface rather than a WRONG one — silence is honest, and it turns a lie into an
    absence while cli migrates (their 2.4). An unknown surface is refused outright;
    a caller may not record a surface it did not use.
    """
    out = dict(change_dict)
    out["stage"] = SPEC_APPROVED_STAGE
    out["spec_approved_by"] = approver.name
    when = f" {attested_at}" if attested_at else ""
    if surface is not None:
        if surface not in ATTESTATION_SURFACES:
            raise SpecLifecycleError(
                f"unknown attestation surface {surface!r}; known surfaces are "
                f"{list(ATTESTATION_SURFACES)}"
            )
        out["approved_by"] = f"{approver.name} (spec-approved{when}, {SURFACE_MARKER} {surface})"
    else:
        # A caller that does not say is recorded as NOT SAYING. Silence is honest;
        # the hardcoded console was not (see the docstring).
        out["approved_by"] = f"{approver.name} (spec-approved{when})"
    return out


# ---------------------------------------------------------------------------
# delivery mode + gate-gated auto-archive (console-lifecycle-actions 2.1)


def read_delivery(change: Mapping[str, Any]) -> str | None:
    """The explicit ``delivery`` on a change (``hitl``/``auto``), or ``None`` if unset.

    A value outside :data:`DELIVERY_MODES` is treated as unset (``None``) —
    :func:`resolve_delivery` then falls back to the policy default.
    """
    value = change.get("delivery")
    return value if value in DELIVERY_MODES else None


def resolve_delivery(change: Mapping[str, Any], policy: SpecPolicy) -> str:
    """The effective delivery mode: the change's explicit ``delivery`` wins, else
    ``policy.delivery_default``, else :data:`DEFAULT_DELIVERY` (D3).

    Claude session permission modes are NOT a source (D3) — only the durable
    ``.openspec.yaml`` field and the program policy default.
    """
    explicit = read_delivery(change)
    if explicit is not None:
        return explicit
    return policy.delivery_default


@dataclass(frozen=True)
class AutoArchiveDecision:
    """Whether a ``verified`` change may auto-archive itself, and why not (D4)."""

    archive: bool
    reasons: tuple[str, ...] = ()


def auto_archive_decision(
    change: Mapping[str, Any],
    policy: SpecPolicy,
    *,
    archive_gate: GateDecision,
) -> AutoArchiveDecision:
    """Decide the automatic ``verified → archived`` transition (D4).

    Auto-archive runs ONLY when delivery resolves to ``auto``, the change is at
    ``verified``, and the archive gate PASSES CLEANLY — ``allowed`` AND NOT
    ``waived`` (a warn/self-waive is not a pass; auto skips the human-acceptance
    stop, never a gate). Pass the result of :func:`check_archive_gate` as
    ``archive_gate``. Autonomy is gate-gated, and stays visible via the delivery
    badge the surfaces render.
    """
    reasons: list[str] = []
    if resolve_delivery(change, policy) != "auto":
        reasons.append("delivery is not 'auto' (human acceptance required)")
    if change.get("stage") != "verified":
        reasons.append(f"auto-archive only from 'verified'; current stage {change.get('stage')!r}")
    if not archive_gate.allowed:
        reasons.append("archive gate refuses")
    elif archive_gate.waived:
        reasons.append("archive gate only passes under a waiver, not cleanly")
    return AutoArchiveDecision(archive=not reasons, reasons=tuple(reasons))


def apply_auto_archive(change_dict: dict[str, Any]) -> dict[str, Any]:
    """Return ``change_dict`` advanced to ``archived``, recorded like any archive (D4).

    Pure — returns a new dict. Records an ``archived_by`` marker noting the
    gate-passing automatic transition so the audit trail is explicit. The caller
    guards with :func:`auto_archive_decision` first.
    """
    out = dict(change_dict)
    out["stage"] = "archived"
    out["archived_by"] = "auto (delivery: auto, gate-passing)"
    return out


__all__ = [
    "OUTCOME_REQUIRED_STAGE",
    "OutcomeCheck",
    "check_outcome_link",
    "CTO_ROLE",
    "DEFAULT_DELIVERY",
    "DEFAULT_ENFORCEMENT",
    "DEFAULT_LEVEL",
    "DELIVERY_MODES",
    "ENFORCEMENT_MODES",
    "GATES",
    "PROCESS_LEVELS",
    "RESEARCH_STAGES",
    "SPEC_APPROVED_STAGE",
    "STAGES",
    "AutoArchiveDecision",
    "GateDecision",
    "Ratification",
    "SpecLifecycleError",
    "SpecPolicy",
    "TransitionValidation",
    "amendment_reenters_review",
    "apply_auto_archive",
    "apply_ratification",
    "apply_spec_approved",
    "auto_archive_decision",
    "check_archive_gate",
    "check_dispatch_gate",
    "check_merge_gate",
    "has_approval",
    "has_cto",
    "is_forward_transition",
    "is_research",
    "next_stage",
    "parse_spec_policy",
    "ratifications_in_month",
    "ratify",
    "read_delivery",
    "read_openspec",
    "read_stage",
    "resolve_delivery",
    "resolve_spec_approver",
    "resolve_spec_policy",
    "set_stage",
    "solutions_stage_required",
    "spec_approved_reached",
    "stage_index",
    "validate_spec_approved_transition",
]
