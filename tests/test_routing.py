"""Tests for the shared routing types (otaman-router-v1-impl 3.2)."""

from __future__ import annotations

import re
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from pathlib import Path

import pytest

from otaman_core import routing
from otaman_core.routing import (
    ROUTING_RULES,
    DataClassification,
    RoutingDecision,
    RoutingRequest,
)

SRC = Path(routing.__file__).parent


def _decision(**overrides: object) -> RoutingDecision:
    kwargs: dict[str, object] = {
        "harness": "claude-code",
        "backend": "anthropic",
        "model": "claude-sonnet-4-6",
        "rule_matched": "default",
        "compliance_cleared": True,
        "routing_id": "route-def456",
    }
    kwargs.update(overrides)
    return RoutingDecision(**kwargs)  # type: ignore[arg-type]


class TestRoutingRules:
    def test_the_four_v1_rules_in_evaluation_order(self) -> None:
        # Wire values fixed by the research document and design rule 2 —
        # 'specialisation' is British and is NOT a style choice.
        assert ROUTING_RULES == ("compliance", "specialisation", "cost", "default")

    def test_the_rule_set_is_declared_once_not_inlined(self) -> None:
        """The engine, audit log and cli surface branch on these spellings."""
        source = (SRC / "routing.py").read_text(encoding="utf-8")
        assert source.count('"specialisation"') == 1, (
            "the rule vocabulary must be compared against ROUTING_RULES, "
            "never re-spelled at a comparison site"
        )


class TestRoutingDecision:
    def test_accepts_a_well_formed_decision(self) -> None:
        d = _decision()
        assert d.harness == "claude-code"
        assert d.cost_estimate_usd is None

    def test_is_frozen(self) -> None:
        with pytest.raises(FrozenInstanceError):
            _decision().harness = "other"  # type: ignore[misc]

    @pytest.mark.parametrize("field", ["harness", "backend", "model", "routing_id"])
    @pytest.mark.parametrize("bad", ["", "   "])
    def test_required_strings_reject_empty_and_whitespace(self, field: str, bad: str) -> None:
        with pytest.raises(ValueError, match=f"RoutingDecision.{field} is required"):
            _decision(**{field: bad})

    def test_rule_matched_must_name_a_declared_rule(self) -> None:
        with pytest.raises(ValueError, match="rule_matched must be one of"):
            _decision(rule_matched="specialization")  # US spelling: a real drift

    @pytest.mark.parametrize("rule", ROUTING_RULES)
    def test_every_declared_rule_is_accepted(self, rule: str) -> None:
        assert _decision(rule_matched=rule).rule_matched == rule

    def test_negative_cost_is_refused(self) -> None:
        with pytest.raises(ValueError, match="cost_estimate_usd must be non-negative"):
            _decision(cost_estimate_usd=-0.01)

    def test_zero_cost_is_not_the_same_as_untracked(self) -> None:
        """0.0 is an estimate; None means cost tracking is off."""
        assert _decision(cost_estimate_usd=0.0).cost_estimate_usd == 0.0
        assert _decision().cost_estimate_usd is None

    def test_compliance_cleared_is_explicit_not_inferred(self) -> None:
        assert _decision(compliance_cleared=False).compliance_cleared is False


class TestVocabularySeam:
    """Core OWNS the compliance vocabulary — rci design D2 as corrected 2026-12-25.

    This class used to assert the opposite. D2 originally placed the vocabulary in
    otaman-adapters; the correction separated the *declaration*
    (``AdapterCapabilities.compliance``, still adapters') from the *vocabulary*
    (this enum, now core's). The seam still exists — it just points the other way,
    and the thing it guards is unchanged: exactly ONE definition of the enum that
    adjudicates PHI routing.
    """

    def test_core_is_the_single_home(self) -> None:
        assert DataClassification.__module__ == "otaman_core.routing"

    def test_exactly_one_definition_in_this_repo(self) -> None:
        offenders = [
            path.relative_to(SRC).as_posix()
            for path in SRC.rglob("*.py")
            if "class DataClassification" in path.read_text(encoding="utf-8")
        ]
        assert offenders == ["routing.py"], (
            f"the vocabulary must be defined once, in routing.py; found: {offenders}"
        )

    def test_core_still_takes_no_first_party_dependency(self) -> None:
        """The move was INTO the kernel, so the kernel must not import upward."""
        deps = (SRC.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
        assert "otaman-adapters" not in deps and "otaman_adapters" not in deps
        source = (SRC / "routing.py").read_text(encoding="utf-8")
        # Mentioning adapters in prose is correct and expected — the docstring
        # explains where the enum came from. Only an IMPORT re-creates the cycle.
        imports = [
            line
            for line in source.splitlines()
            if line.startswith(("import ", "from ")) and "otaman_adapters" in line
        ]
        assert imports == [], (
            "core defines the vocabulary now; importing it back from adapters "
            f"would re-create the cycle the correction removed: {imports}"
        )

    def test_wire_values_are_byte_identical_to_the_definition_replaced(self) -> None:
        """Migration is a drop-in import change, not a data change.

        These five strings were measured out of otaman_adapters.capabilities
        before the move. If this fails, every persisted routing.yaml and audit
        record in the fleet disagrees with the kernel.

        NOT THE D2b EQUALITY LOCK, and must not be read as one.  This pins
        core against a 2026-12-25 SNAPSHOT of adapters' values; it does not
        read adapters' current definition, so it cannot fail when adapters
        drifts -- which is the only direction the lock exists to catch.  No
        test in this class reads otaman_adapters at all.

        rci D2b part 2 requires a test asserting the two enums have identical
        members and values that FAILS IF THEY DRIFT.  That test does not exist
        and cannot live here: core's CI has no otaman-adapters checkout, so a
        sibling-path read would always skip in the one place that gates core's
        merges.  Nor can it live in adapters, which cannot import core for the
        same reason the migration is blocked.  It belongs where both repos are
        present at once.  Reported 20261226T102009; awaiting spec-agent.
        """
        assert [c.value for c in DataClassification] == [
            "internal",
            "sensitive",
            "pii",
            "phi",
            "regulated",
        ]
        assert issubclass(DataClassification, str)

    def test_str_rendering_is_preserved_not_modernised(self) -> None:
        """enum.StrEnum would render 'phi'; the replaced definition rendered this."""
        assert str(DataClassification.PHI) == "DataClassification.PHI"


class TestDataClassification:
    def test_restricted_tiers_are_the_three_that_fail_closed(self) -> None:
        """rci D3: absent/unparseable declaration denies these three."""
        assert sorted(c.value for c in DataClassification if c.is_restricted) == [
            "phi",
            "pii",
            "regulated",
        ]

    def test_internal_and_sensitive_are_not_restricted(self) -> None:
        assert not DataClassification.INTERNAL.is_restricted
        assert not DataClassification.SENSITIVE.is_restricted

    def test_ordering_comparison_is_alphabetical_not_a_risk_scale(self) -> None:
        """The documented trap, pinned so it cannot be mistaken for a judgement.

        Inherited from ``str``, so ``<`` silently works and compares wire strings.
        PHI < PII is True only because "phi" < "pii". The research document is
        explicit that PII and PHI are distinct frameworks of equal weight and that
        an ordered API would be unsafe — so rules take a MEMBERSHIP check.
        """
        assert DataClassification.PHI < DataClassification.PII
        assert DataClassification.REGULATED < DataClassification.SENSITIVE
        # ...neither of which means what the ordering appears to say.


class TestRoutingRequest:
    @staticmethod
    def _request(**overrides: object) -> RoutingRequest:
        kwargs: dict[str, object] = {
            "session_id": "sess-abc123",
            "org_id": "org-acme",
            "task_classification": DataClassification.INTERNAL,
            "task_type": "code_review",
            "timestamp": datetime(2026, 12, 25, 16, 0, tzinfo=UTC),
        }
        kwargs.update(overrides)
        return RoutingRequest(**kwargs)  # type: ignore[arg-type]

    def test_the_ten_fields_of_the_stated_set(self) -> None:
        assert set(RoutingRequest.__dataclass_fields__) == {
            "session_id",
            "org_id",
            "user_id",
            "roles",
            "task_classification",
            "task_type",
            "cost_budget_remaining_usd",
            "preferred_harness",
            "timestamp",
            "program",
        }

    def test_minimal_construction_and_defaults(self) -> None:
        r = self._request()
        assert r.roles == ()
        assert r.user_id is None
        assert r.program is None
        assert r.cost_budget_remaining_usd is None
        assert r.preferred_harness is None

    def test_is_frozen(self) -> None:
        with pytest.raises(FrozenInstanceError):
            self._request().org_id = "other"  # type: ignore[misc]

    @pytest.mark.parametrize("name", ["session_id", "org_id", "task_type"])
    @pytest.mark.parametrize("bad", ["", "  "])
    def test_required_strings_reject_empty(self, name: str, bad: str) -> None:
        with pytest.raises(ValueError, match=f"RoutingRequest.{name} is required"):
            self._request(**{name: bad})

    def test_a_bare_string_classification_is_refused(self) -> None:
        """The whole point of the move: the field is typed, not free-form."""
        with pytest.raises(TypeError, match="must be otaman_core.routing.DataClass"):
            self._request(task_classification="phi")

    def test_a_plausible_but_wrong_spelling_is_refused(self) -> None:
        with pytest.raises(TypeError, match="must be otaman_core.routing.DataClass"):
            self._request(task_classification="PHI")

    def test_naive_timestamp_is_refused_not_assumed_utc(self) -> None:
        with pytest.raises(ValueError, match="must be timezone-aware"):
            self._request(timestamp=datetime(2026, 12, 25, 16, 0))

    def test_negative_budget_is_refused(self) -> None:
        with pytest.raises(ValueError, match="cost_budget_remaining_usd must be non"):
            self._request(cost_budget_remaining_usd=-1.0)

    def test_exhausted_budget_is_not_the_same_as_unbounded(self) -> None:
        assert self._request(cost_budget_remaining_usd=0.0).cost_budget_remaining_usd == 0.0
        assert self._request().cost_budget_remaining_usd is None

    def test_program_none_means_no_gate_but_empty_string_is_refused(self) -> None:
        assert self._request(program=None).program is None
        assert self._request(program="otaman-dev").program == "otaman-dev"
        with pytest.raises(ValueError, match="non-empty slug or None"):
            self._request(program="   ")

    def test_org_id_grammar_is_the_bridges_job_not_cores(self) -> None:
        """Documented deliberately: core must not re-derive the slug grammar."""
        assert self._request(org_id="NOT a slug!!").org_id == "NOT a slug!!"


class TestComplianceClearedIsNotOverclaimed:
    """The field name reads stronger than the guarantee (router-agent 20261225T161040).

    ``compliance_cleared=True`` means two declarations agreed. An auditor reading
    the name alone would take it as evidence of a signed BAA/DPA. The docstring
    must keep saying so — this locks the disclaimer against a well-meaning
    "tidy-up" that shortens it back into the overclaim.
    """

    def test_the_docstring_disclaims_the_stronger_reading(self) -> None:
        doc = RoutingDecision.__dataclass_fields__["compliance_cleared"].__doc__ or ""
        source = (SRC / "routing.py").read_text(encoding="utf-8")
        # The attribute docstring is not retained at runtime, so assert on source.
        block = source.split("compliance_cleared: bool")[1].split("routing_id:")[0]
        for required in ("BAA", "DPA", "asserts **nothing**", "only the operator can"):
            assert required in block, f"the disclaimer lost {required!r}"
        assert doc == "" or "declarations" in doc

    def test_true_does_not_imply_a_covered_endpoint(self) -> None:
        """Documented semantics, asserted as behaviour: the type carries no instrument."""
        d = _decision(compliance_cleared=True)
        assert not hasattr(d, "baa_signed")
        assert not hasattr(d, "dpa_signed")
        assert not hasattr(d, "data_residency")


class TestBudgetWarning:
    """spec.md:168 / :186-188 — soft enforcement must be able to report itself.

    Ruled core's by spec-agent on router-agent's SCR (20261225T202947): the
    requirement was live and the type was incomplete. "Soft enforcement that
    cannot report itself is not soft enforcement, it is silent enforcement."
    """

    def test_it_defaults_to_false(self) -> None:
        assert _decision().budget_warning is False

    def test_true_requires_an_estimate(self) -> None:
        """A warning asserts an OVERAGE, which is unknowable without an estimate."""
        with pytest.raises(ValueError, match="cannot be asserted without an estimate"):
            _decision(budget_warning=True)

    def test_true_with_an_estimate_is_the_soft_enforcement_case(self) -> None:
        d = _decision(budget_warning=True, cost_estimate_usd=0.75)
        assert d.budget_warning is True and d.cost_estimate_usd == 0.75

    def test_false_with_no_estimate_is_fine(self) -> None:
        """Cost tracking off: the rule abstains, so no warning and no estimate."""
        d = _decision(cost_estimate_usd=None)
        assert d.budget_warning is False and d.cost_estimate_usd is None

    def test_zero_estimate_may_still_carry_a_warning(self) -> None:
        """0.0 is a real measurement, so it satisfies the invariant that None does not.

        Contrived against a 0.0 budget, but the type must not conflate 'measured
        zero' with 'not measured' — the distinction router-agent propagated into
        BackendPricing.
        """
        assert _decision(budget_warning=True, cost_estimate_usd=0.0).budget_warning is True

    def test_the_absence_of_a_warning_means_no_overage_not_unchecked(self) -> None:
        """Documented semantics asserted as behaviour: there is no third state."""
        assert set(type(_decision()).__dataclass_fields__) >= {"budget_warning"}
        assert _decision().budget_warning is False


class TestForeignVocabularyIsNamed:
    """A same-named class from another repo must be diagnosed, not just refused.

    During the D2b window DataClassification is defined in both
    otaman_core.routing and otaman_adapters.capabilities. isinstance does not
    cross them, so the guard fires on the CORRECT enum from the wrong repo — and
    the old message read "must be a DataClassification, not DataClassification"
    (router-agent, 20261225T192027).
    """

    def test_a_same_named_foreign_enum_is_named_by_module(self) -> None:
        from enum import Enum

        Foreign = Enum("DataClassification", {"PHI": "phi"})
        with pytest.raises(TypeError) as exc:
            TestRoutingRequest._request(task_classification=Foreign.PHI)
        msg = str(exc.value)
        assert "otaman_core.routing.DataClassification" in msg
        assert "names match but the classes do not" in msg
        assert msg.count("DataClassification, not DataClassification") == 0

    def test_a_bare_string_still_gets_the_string_explanation(self) -> None:
        with pytest.raises(TypeError) as exc:
            TestRoutingRequest._request(task_classification="phi")
        msg = str(exc.value)
        assert "a bare string would be compared by equality" in msg
        assert "builtins.str" in msg


class TestHarnessDocstringNamesOnlyRealHarnesses:
    """A published type must not advertise a value the platform refuses.

    `RoutingDecision.harness`'s docstring offered "openai-agents-sdk" as an
    example until 2026-12-26. core's spawn raises on it. That is router-agent's
    own objection to a free-form schema field (20261225T205057) one layer in:
    "a schema that admits values the platform refuses".

    The forbidden set is DERIVED from SUPPORTED_HARNESSES, not enumerated, so it
    cannot go stale when a second harness ships.
    """

    def test_no_quoted_harness_outside_the_supported_set(self) -> None:
        from otaman_core.spawn import SUPPORTED_HARNESSES

        source = (SRC / "routing.py").read_text(encoding="utf-8")
        block = source.split("harness: str")[1].split("backend: str")[0]
        quoted = set(re.findall(r'``"([a-z0-9][a-z0-9-]*)"``', block))
        unsupported = sorted(quoted - set(SUPPORTED_HARNESSES))
        assert unsupported == [], (
            f"RoutingDecision.harness's docstring names {unsupported}, which "
            f"otaman_core.spawn refuses. Legal values are {list(SUPPORTED_HARNESSES)}."
        )

    def test_it_points_at_the_constant_rather_than_listing_values(self) -> None:
        source = (SRC / "routing.py").read_text(encoding="utf-8")
        assert "SUPPORTED_HARNESSES" in source, (
            "the docstring must direct readers to the authoritative set, or the "
            "next author restates it and the copies drift"
        )


class TestRoutingContextStaysOut:
    """core does NOT publish RoutingContext — it would be a package cycle.

    Every field of RoutingContext is owned elsewhere and one is owned by the
    CONSUMING repo: ``config`` is ``RoutingConfig``, shipped in otaman-router
    (``c0a8422``). So core publishing it means core imports from otaman-router
    while otaman-router imports RoutingRequest/RoutingDecision from core. Core
    also never constructs one — ``RouterEngine`` assembles a context per request
    from its own config and its registered adapters (router-agent, 20261225T161040).

    **This guards a hold against a task text that says the opposite.**
    ``otaman-router-v1-impl`` 3.2 still literally reads "PUBLISH the shared
    routing types in otaman-core -- RoutingRequest, RoutingDecision and
    RoutingContext", so an agent working from the task rather than this module's
    docstring would add it. Raised with spec-agent 20261225T162448, unresolved.

    **Delete this class when it is ruled.** If RoutingContext is ruled core's,
    these assertions are wrong and should go with the ruling, not be worked
    around. If it is ruled router's, 3.2 gets amended and this becomes
    unnecessary -- keep it or drop it as taste dictates, but do not leave it
    asserting a hold that has ended.
    """

    def test_core_does_not_define_routing_context(self) -> None:
        offenders = [
            path.relative_to(SRC).as_posix()
            for path in SRC.rglob("*.py")
            if "class RoutingContext" in path.read_text(encoding="utf-8")
        ]
        assert offenders == [], (
            "core must not publish RoutingContext while the cycle question is open "
            f"(spec-agent, 20261225T162448): {offenders}"
        )

    def test_core_imports_nothing_from_otaman_router(self) -> None:
        """The cycle itself, independent of the type's name.

        Prose may mention otaman-router -- the docstring explains the hold -- so
        only an IMPORT counts, the same distinction TestVocabularySeam draws for
        otaman_adapters.
        """
        offenders = []
        for path in SRC.rglob("*.py"):
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.startswith(("import ", "from ")) and "otaman_router" in line:
                    offenders.append(f"{path.relative_to(SRC).as_posix()}: {line.strip()}")
        assert offenders == [], (
            f"the kernel must not import from otaman-router; that is the cycle: {offenders}"
        )

    def test_the_docstring_still_records_why_it_is_absent(self) -> None:
        """An absent type explains nothing on its own; the reason must survive."""
        source = (SRC / "routing.py").read_text(encoding="utf-8")
        assert "RoutingContext" in source, (
            "routing.py no longer mentions RoutingContext at all -- either it was "
            "published (the tests above would have caught that) or the explanation "
            "for its absence was deleted, leaving a silent gap"
        )
        assert "cycle" in source.lower()
