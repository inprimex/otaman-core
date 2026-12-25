"""Shared routing types — the contract between the bridge and the router.

``otaman_core.routing`` is the declared canonical home for the routing types
(``otaman-router-v1-impl`` tasks.md:54-62: three consumers — the engine, the
bridge client and the cli operator surface — so the definition lives here and
every consumer asserts against it, never a local copy).

**Deliberately NOT in this module:**

``RoutingContext``.  Every one of its fields is owned elsewhere and one is owned
by the consuming repo — ``RoutingContext.config`` is ``RoutingConfig``, shipped
in otaman-router (``c0a8422``).  Publishing it here would mean core imports
``RoutingConfig`` from otaman-router while otaman-router imports
``RoutingRequest``/``RoutingDecision`` from core: a package-level cycle.  Core
also never constructs one — ``RouterEngine`` assembles a context per request from
its own config and its registered adapters.  Task 3.2 still names it; the cycle
was raised with spec-agent (20261225T162448) and it stays out until ruled.

``RoutingNoEligibleBackend``.  Agreed router-side: the rules raise it and the
HTTP layer turns it into the 409, which the bridge reads from the response body
rather than catching across a process boundary.  It would become core's only if
the in-process mode ever makes the bridge catch it directly.

Field definitions here follow ``otaman-router-v1-design`` research document
``routing-decision-type.md`` (task 1.3), which carries no reference to the
compliance vocabulary and so is publishable independently of the above.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum


# UP042 (prefer enum.StrEnum) is deliberately suppressed: StrEnum changes what
# ``str()``/f-strings yield — ``"phi"`` instead of ``"DataClassification.PHI"`` —
# and this enum must be a BYTE-IDENTICAL drop-in for the otaman-adapters
# definition it replaces, whose consumers' logs and audit records already
# render it the old way.  Switching is a deliberate behaviour change for
# adapters-agent to make, not a lint fix.
class DataClassification(str, Enum):  # noqa: UP042
    """Sensitivity tiers for the data a task may touch — the compliance vocabulary.

    Moved here from ``otaman_adapters.capabilities`` by the 2026-12-25 correction
    to ``routing-compliance-intersection`` design D2, which separated two things
    the original ruling had merged: the *declaration* of what clearances a given
    adapter grants (``AdapterCapabilities.compliance``, which stays in
    otaman-adapters and stays authoritative) from the *vocabulary* those
    clearances are drawn from, which is this enum.  It lived in adapters for want
    of a kernel home, not by design.

    Values are the wire format and are byte-identical to the adapters definition
    they replace — the migration is a drop-in import change, not a data change.

    **Not an ordered risk scale.**  The tiers express increasing compliance
    burden, but ``PII`` and ``PHI`` are distinct frameworks of roughly equal
    weight, not successive rungs.  Rules take a MEMBERSHIP check against a
    backend's declared list — never a ``>=`` against a threshold.  See
    :meth:`is_restricted` and the note on comparison below.

    .. warning::

       Because this is a ``str`` enum, Python's ``<`` works and compares the
       *wire strings*: ``PHI < PII`` is ``True`` because ``"phi" < "pii"``.  That
       is alphabetical, not a judgement about sensitivity, and
       ``test_ordering_comparison_is_alphabetical_not_a_risk_scale`` pins it so
       nobody mistakes it for one.  Never gate a routing decision on ``<``/``>``.
    """

    INTERNAL = "internal"
    SENSITIVE = "sensitive"
    PII = "pii"
    PHI = "phi"
    REGULATED = "regulated"

    @property
    def is_restricted(self) -> bool:
        """Whether this tier needs an instrument (BAA/DPA/residency) behind it.

        ``True`` for :attr:`PII`, :attr:`PHI` and :attr:`REGULATED` — the three
        tiers for which ``routing-compliance-intersection`` D3 rules that an
        absent or unparseable adapter declaration FAILS CLOSED.  Exposed so the
        engine states that set once rather than re-listing it per rule.
        """
        return self in _RESTRICTED


#: Tiers an unknown clearance set must never be assumed to cover (rci D3: an
#: absent or unparseable adapter declaration fails CLOSED for these).  Declared
#: here so the engine, the bridge and the operator surface share one list.
_RESTRICTED: frozenset[DataClassification] = frozenset(
    {
        DataClassification.PII,
        DataClassification.PHI,
        DataClassification.REGULATED,
    }
)


#: The v1 routing rules, in evaluation order.  ``RoutingDecision.rule_matched``
#: names the rule that produced the decision, and the router's engine, the
#: bridge's audit log and the cli operator surface all branch on these spellings
#: — so they are declared once, here, rather than inlined at each comparison.
#: British spelling of ``specialisation`` is the wire value; it is fixed by the
#: research document and the design's rule 2, not a style choice.
ROUTING_RULES: tuple[str, ...] = ("compliance", "specialisation", "cost", "default")


@dataclass(frozen=True)
class RoutingDecision:
    """A router's answer for one ``RoutingRequest``.

    Returned on the happy path only — 200 OK for the HTTP sidecar, or a direct
    return in in-process mode.  The absence of an eligible backend and the
    router being unavailable are raised as dedicated exceptions rather than
    encoded in a nullable decision, so the error path cannot be read as a
    successful route (research document task 1.3; design Q8).

    The bridge consumes this to configure the session: ``harness`` selects the
    adapter implementation, ``backend`` and ``model`` are passed to it as its
    model-provider configuration.
    """

    harness: str
    """Harness identifier, matching the adapter's ``runtime_id``.

    The legal values are :data:`otaman_core.spawn.SUPPORTED_HARNESSES` — today
    exactly ``("claude-code",)``, enforced with a raise in
    :class:`~otaman_core.spawn.SpawnRequest`.  Enumerate from there rather than
    restating the list; otaman-router's config schema does
    (``routing-yaml-schema.json``'s ``harness`` enum, asserted equal to the
    constant by its own seam test).

    This docstring previously offered a SECOND, unsupported harness as an
    example — one core refuses to spawn.  A published type advertising a value
    the platform rejects is the same defect router-agent raised against a
    free-form schema field (20261225T205057), one layer in and written by me.
    The offending value is named in the commit and in the test that now forbids
    it, deliberately not here: a docstring that quotes an illegal value is how
    the next reader learns it as a legal one.
    """

    backend: str
    """Backend identifier (e.g. ``"anthropic"``, ``"azure-openai"``,
    ``"vllm"``)."""

    model: str
    """Model within that backend (e.g. ``"llama-3.3-70b-instruct"``), resolved
    by the router from the ``routing.yaml`` backend block."""

    rule_matched: str
    """Which of :data:`ROUTING_RULES` produced this decision.  Recorded in the
    session audit log for traceability."""

    compliance_cleared: bool
    """Both *declarations* named the request's classification — and nothing more.

    Specifically: the operator's ``routing.yaml`` list for the selected backend
    included the classification, AND the serving adapter's ``compliance`` field
    did too.  It asserts **nothing** about whether the endpoint is actually
    covered by a BAA, a DPA, a data-residency guarantee, or any other
    instrument.  The router cannot know that; only the operator can.

    The field name reads stronger than it is, which is the hazard: an auditor
    who sees ``compliance_cleared=True`` on a PHI route will otherwise take it
    as evidence of a signed BAA.  It is evidence of two declarations agreeing
    (router-agent, 20261225T161040; the amended spec carries a scenario for
    exactly this — "a permit does not assert that the endpoint is covered").

    ``False`` is not returned in normal operation — the router raises rather
    than return an uncleared route — but the field is explicit so consumers can
    assert it and the audit log records it unambiguously, rather than by
    inference from the absence of an error."""

    routing_id: str
    """Unique id for this decision, format ``"route-<uuid4-short>"``.
    Cross-referenced in the session audit log."""

    cost_estimate_usd: float | None = None
    """Estimated cost for this session in USD, from the LiteLLM pricing feed or
    the static fallback.  ``None`` when cost tracking is disabled
    (``routing.yaml`` ``cost.source: none``) — which is distinct from a
    genuinely estimated ``0.0``."""

    budget_warning: bool = False
    """The served route EXCEEDS the remaining budget, under soft enforcement.

    ``True`` only in the case ``spec.md:186-188`` describes: ``cost.budget_enforcement``
    is ``soft``, the cheapest eligible backend would exceed
    ``RoutingRequest.cost_budget_remaining_usd``, and the router serves it anyway
    with ``200 OK``.  Every other path leaves it ``False``:

    * within budget — nothing to warn about;
    * no budget set (``cost_budget_remaining_usd is None``) — the cost rule
      returns ``None`` and evaluation falls through (``spec.md:190-192``), so it
      never forms an opinion;
    * ``hard`` enforcement over budget — the router returns ``409 Conflict``
      (``spec.md:166``) and there is no decision to carry a field.

    So ``False`` means "no overage", not "not checked", and the absence of a
    warning is load-bearing rather than merely a default.

    Added by spec-agent's ruling on router-agent's SCR (20261225T202947): the
    requirement at ``spec.md:168`` was already live and the type was incomplete —
    "soft enforcement that cannot report itself is not soft enforcement, it is
    silent enforcement"."""

    def __post_init__(self) -> None:
        for name in ("harness", "backend", "model", "routing_id"):
            value = getattr(self, name)
            if not value or not value.strip():
                raise ValueError(f"RoutingDecision.{name} is required")
        if self.rule_matched not in ROUTING_RULES:
            raise ValueError(
                f"RoutingDecision.rule_matched must be one of {list(ROUTING_RULES)}; "
                f"got {self.rule_matched!r}"
            )
        if self.cost_estimate_usd is not None and self.cost_estimate_usd < 0:
            raise ValueError("RoutingDecision.cost_estimate_usd must be non-negative")
        if self.budget_warning and self.cost_estimate_usd is None:
            # A warning asserts the route EXCEEDS a budget, which cannot be known
            # without an estimate: with cost tracking off the rule has no pricing
            # and returns None rather than an opinion (spec.md:190-192). Refusing
            # the pair keeps "warned" from being readable as "we think it is
            # expensive but did not measure" -- the same distinction
            # cost_estimate_usd=None vs 0.0 already draws.
            raise ValueError(
                "RoutingDecision.budget_warning is True with cost_estimate_usd=None: "
                "a budget overage cannot be asserted without an estimate. With cost "
                "tracking disabled the cost rule abstains rather than warning."
            )


@dataclass(frozen=True)
class RoutingRequest:
    """What the bridge sends the router at session start.

    Ten fields: the nine from ``otaman-router-v1-design`` research task 1.2, plus
    :attr:`program`, without which the lifecycle gate at ``spec.md:244`` cannot be
    evaluated at all (router-agent, 20261225T161040).

    The bridge populates every field from its session context and JWT claims and
    is the authority on their correctness; the router validates shape, not
    provenance.  Note in particular that ``org_id``'s slug grammar is NOT checked
    here — the bridge validates it before constructing the request, and core
    re-deriving that grammar would be a second definition of it.
    """

    session_id: str
    """Correlation key for this session, echoed into the audit log and into
    :attr:`RoutingDecision.routing_id`'s suffix.  Opaque; a UUID is recommended."""

    org_id: str
    """Organisation slug selecting the per-org ``routing.yaml`` overlay.  In Mode 1
    (CE, no Zitadel) the bridge synthesises it from ``OtamanRoots.org.slug``, which
    may be the synthesised ``"default"``."""

    task_classification: DataClassification
    """Sensitivity of the data this session will handle, assessed by the bridge
    from the org's compliance posture, the task type, the tools requested and the
    user's role.  Drives compliance (rule 1) — the safety-critical rule."""

    task_type: str
    """Free-form label for the kind of work (``"code_review"``, ``"summarise"``).
    Drives specialisation (rule 2) via ``routing.yaml``, so new task types need no
    code change; unknown values fall through to the default rule without error."""

    timestamp: datetime
    """When the request was made.  Must be timezone-aware — a naive datetime is
    refused rather than assumed UTC, because the audit trail and future
    budget-window maths cannot be correct about an ambiguous instant."""

    user_id: str | None = None
    """Authenticated user (Zitadel ``sub``); ``None`` in Mode 1, where there are no
    authenticated users.  Audit trail only in v1."""

    roles: tuple[str, ...] = ()
    """Roles asserted in the JWT; empty in Mode 1.

    **Carried but unread.** No v1 rule consults this (router-agent,
    20261225T161040). It is here so the audit trail is complete and so v2 need not
    change the wire format — but nothing honours it today, and a role-based
    expectation built on it will silently not be enforced."""

    cost_budget_remaining_usd: float | None = None
    """Remaining budget in USD.  ``None`` means no budget constraint — rule 3
    still prefers the cheapest eligible backend but enforces no ceiling.  Distinct
    from ``0.0``, which is a real exhausted budget."""

    preferred_harness: str | None = None
    """A caller's hint, applied only as a tie-break after rules 1-3.  If the
    preferred harness is not compliant, it is ignored and the compliant result is
    returned — the hint can never widen what compliance permits."""

    program: str | None = None
    """Program identity, for the lifecycle gate at ``spec.md:244``.

    ``None`` means no gate: the program is treated as ``active``, which is the
    Mode 1 / single-program CE case.  Core supplies the field and the read point
    (:func:`otaman_core.lifecycle.read_program_state`); the ENGINE applies the
    rule, because ``limited -> serve`` / ``suspended -> 409`` / ``archived ->
    drop + 409`` are HTTP outcomes and core has no business deciding those."""

    def __post_init__(self) -> None:
        for name in ("session_id", "org_id", "task_type"):
            value = getattr(self, name)
            if not value or not value.strip():
                raise ValueError(f"RoutingRequest.{name} is required")
        if not isinstance(self.task_classification, DataClassification):
            actual = type(self.task_classification)
            actual_name = f"{actual.__module__}.{actual.__qualname__}"
            if actual.__qualname__ == DataClassification.__qualname__:
                # Same name, different class. Reported by router-agent
                # (20261225T192027) while building rule 1 inside the migration
                # window, where the old message rendered as "must be a
                # DataClassification, not DataClassification" and diagnosed
                # nothing. The guard is right to refuse a foreign class; it also
                # has to say WHICH one.
                detail = (
                    " — the names match but the classes do not. "
                    "routing-compliance-intersection D2b holds the vocabulary "
                    "defined in BOTH repos until otaman-adapters re-exports, and "
                    "isinstance does not cross them (value, hash and membership "
                    "all do). Import it from otaman_core.routing."
                )
            else:
                detail = (
                    " — a bare string would be compared by equality against a "
                    "vocabulary it is not checked against"
                )
            raise TypeError(
                "RoutingRequest.task_classification must be "
                f"otaman_core.routing.DataClassification, not {actual_name}{detail}"
            )
        if self.cost_budget_remaining_usd is not None and self.cost_budget_remaining_usd < 0:
            raise ValueError("RoutingRequest.cost_budget_remaining_usd must be non-negative")
        if self.timestamp.tzinfo is None:
            raise ValueError("RoutingRequest.timestamp must be timezone-aware (use UTC)")
        if self.program is not None and not self.program.strip():
            raise ValueError(
                "RoutingRequest.program must be a non-empty slug or None; an empty "
                "string would read as 'no gate' while looking like a real program"
            )
