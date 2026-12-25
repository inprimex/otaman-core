"""Tests for the shared routing types (otaman-router-v1-impl 3.2)."""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from otaman_core import routing
from otaman_core.routing import ROUTING_RULES, RoutingDecision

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
    """Core does NOT own the compliance vocabulary — design D2.

    The mirror, from core's side, of otaman-adapters' TestComplianceVocabularySeam
    and otaman-router's test_vocabulary_seam. Those lock the owning repo's names
    and the router's abstention; this locks the fact that the kernel has not
    quietly become a third definition of the enum that adjudicates PHI routing.
    """

    def test_core_defines_no_data_classification(self) -> None:
        offenders = [
            path.relative_to(SRC).as_posix()
            for path in SRC.rglob("*.py")
            if "class DataClassification" in path.read_text(encoding="utf-8")
        ]
        assert offenders == [], (
            "DataClassification is owned by otaman_adapters.capabilities (D2); "
            f"re-homing it needs a contract change, not an import fix: {offenders}"
        )

    def test_core_takes_no_first_party_dependency_to_get_the_vocabulary(self) -> None:
        deps = (SRC.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
        assert "otaman-adapters" not in deps and "otaman_adapters" not in deps, (
            "the kernel must not depend on a layer above it; if RoutingRequest "
            "needs the vocabulary, that is spec-agent's ruling to make"
        )

    def test_routing_request_is_held_not_forgotten(self) -> None:
        """If RoutingRequest lands, it must not smuggle in an untyped vocabulary."""
        source = (SRC / "routing.py").read_text(encoding="utf-8")
        if "class RoutingRequest" in source:
            assert "task_classification: str" not in source, (
                "task_classification typed str reintroduces the free-form "
                "security-vocabulary defect (llm_router.py:214 vs :231-235)"
            )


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
