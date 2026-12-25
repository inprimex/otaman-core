"""Shared routing types — the contract between the bridge and the router.

``otaman_core.routing`` is the declared canonical home for the routing types
(``otaman-router-v1-impl`` tasks.md:54-62: three consumers — the engine, the
bridge client and the cli operator surface — so the definition lives here and
every consumer asserts against it, never a local copy).

**Deliberately NOT in this module yet:**

``RoutingRequest``, whose required ``task_classification`` field is typed by
``DataClassification``.  ``routing-compliance-intersection`` design D2 ruled
that the vocabulary's home is ``otaman-adapters``, not here, and
``otaman_adapters.capabilities`` states it owns that name and must not be
re-homed "without a contract change".  Typing the field would therefore make
the kernel import from a layer above it (core has no first-party dependency at
all), and re-declaring the enum here would make core a third definition of the
vocabulary that adjudicates PHI routing.  Escalated 20261225T161146; held until
ruled.  Do not add it by typing the field ``str`` — a security vocabulary
compared by ``==`` with no declared values is the defect recorded against
``llm_router.py`` (:214 refuses a misspelled *key* for this exact reason while
:231-235 admits any *value*).

``RoutingContext``, which has no declared field set anywhere: no research
document, no spec fields, and only the signature at ``spec.md:73`` to show it
exists.  Awaiting router-agent.

Field definitions here follow ``otaman-router-v1-design`` research document
``routing-decision-type.md`` (task 1.3), which carries no reference to the
compliance vocabulary and so is publishable independently of the above.
"""

from __future__ import annotations

from dataclasses import dataclass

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
    """Harness identifier, matching the adapter's ``runtime_id`` (e.g.
    ``"claude-code"``, ``"openai-agents-sdk"``)."""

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
