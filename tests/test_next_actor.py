"""Next-actor derivation (human-attestation-integrity 1.1, 1.2, seam 3.1).

The two rules of design D1 are asserted SEPARATELY on purpose: a fix that only
adds the human still leaves rule 2's lie in place, so a single test covering both
would pass on a half-fix.
"""

from __future__ import annotations

import pytest

from otaman_core.next_actor import (
    HUMAN,
    HUMAN_ACT_BY_GATE,
    NextActor,
    derive_next_actor,
    human_can_unblock,
)
from otaman_core.spec_lifecycle import GATES, parse_spec_policy

BLOCK = parse_spec_policy({"enforcement": "block"})
ASSIGNED = ("cli-agent", "core-agent", "specs-agent")


class TestRuleOneTheHumanIsNamed:
    """1.1 — name the unblocking human when every agent transition is gate-refused."""

    def test_the_measured_instance(self):
        """human-attestation-integrity at authored, which reported three agents for 4h."""
        r = derive_next_actor(
            {"stage": "authored"},
            policy=BLOCK,
            candidates=ASSIGNED,
            change_name="human-attestation-integrity",
        )
        assert r.actors == (HUMAN,)
        assert r.names_human

    def test_the_ACT_is_named_not_just_the_party(self):
        """ "next: human" without the verb is the half-fix that leaves an operator stuck."""
        r = derive_next_actor(
            {"stage": "authored"}, policy=BLOCK, candidates=ASSIGNED, change_name="hai"
        )
        assert r.act and "spec-approve" in r.act
        assert "hai" in r.act

    def test_the_reason_quotes_the_GATE_violation(self):
        r = derive_next_actor(
            {"stage": "authored"}, policy=BLOCK, candidates=ASSIGNED, change_name="hai"
        )
        assert "dispatch gate refuses" in r.reason

    def test_archive_refusal_names_ratify_not_spec_approve(self):
        """A different gate yields a different act — the mapping is per gate."""
        r = derive_next_actor(
            {"stage": "implemented"},
            policy=BLOCK,
            candidates=("spec-agent",),
            change_name="done-change",
            complete=True,
        )
        assert r.actors == (HUMAN,)
        assert r.act == "otaman ratify done-change"


class TestRuleTwoABlockedPartyIsNeverNext:
    """1.2 — the half usually missed. Asserted apart from rule 1."""

    def test_refused_agents_are_absent_from_actors(self):
        r = derive_next_actor(
            {"stage": "authored"}, policy=BLOCK, candidates=ASSIGNED, change_name="hai"
        )
        for agent in ASSIGNED:
            assert agent not in r.actors, f"{agent} is gate-refused and must not be next"

    def test_they_are_still_REPORTED_so_a_surface_can_say_why_not(self):
        """Dropping them silently loses the explanation; rule 2 is about CLAIMING."""
        r = derive_next_actor(
            {"stage": "authored"}, policy=BLOCK, candidates=ASSIGNED, change_name="hai"
        )
        assert r.refused == ASSIGNED

    def test_the_invariant_is_enforced_not_merely_observed(self):
        """Derived in one place so the two lists cannot disagree."""
        with pytest.raises(ValueError, match="rule 2"):
            NextActor(actors=("core-agent", HUMAN), reason="x", refused=("core-agent",))

    def test_a_derivation_naming_nobody_is_refused(self):
        with pytest.raises(ValueError, match="must name someone"):
            NextActor(actors=(), reason="x")


class TestDerivedNotEnumerated:
    """D1: the rule is stated over gate outcomes, so an unlisted stage still works."""

    def test_a_permitting_gate_returns_the_assigned_agents(self):
        r = derive_next_actor(
            {"stage": "spec-approved", "approved_by": "roman"},
            policy=BLOCK,
            candidates=("core-agent",),
            change_name="x",
        )
        assert r.actors == ("core-agent",)
        assert r.act is None
        assert r.refused == ()

    def test_a_stage_this_module_never_names_is_still_answered(self):
        """No stage table here — an invented stage flows through the gate."""
        r = derive_next_actor(
            {"stage": "some-future-stage"}, policy=BLOCK, candidates=ASSIGNED, change_name="x"
        )
        assert r.actors == (HUMAN,) or r.actors == ASSIGNED
        assert isinstance(r.reason, str) and r.reason

    def test_every_gate_has_a_human_act(self):
        """A new gate without a mapping must fail loudly at one place, not fall through."""
        assert set(HUMAN_ACT_BY_GATE) >= set(GATES), (
            f"gates without a human act: {sorted(set(GATES) - set(HUMAN_ACT_BY_GATE))}"
        )


class TestHumanCanUnblock:
    def test_research_changes_are_not_the_humans_problem(self):
        """Gate-exempt: naming the human sends an operator to a verb that does nothing."""
        assert not human_can_unblock({"stage": "pre-proposal"})

    def test_an_already_approved_complete_change_needs_no_human(self):
        assert not human_can_unblock(
            {"stage": "implemented", "approved_by": "roman"}, complete=True
        )

    def test_a_complete_unapproved_change_does(self):
        assert human_can_unblock({"stage": "implemented"}, complete=True)
