"""Schema mirror + drift guard for observers (observers-schema-ratification 1.1-1.2, 4.1).

Task 1.2 says the vocabulary is "not restated anywhere". The schema is YAML and
cannot import a Python constant, so the single-home claim is only true if a test
FAILS when the two copies diverge. That is this file's reason to exist: without
the drift guard, "single home" is a comment, not a property.
"""

from __future__ import annotations

from pathlib import Path

import pytest

try:
    import yaml
except ImportError:
    pytest.skip("PyYAML not installed", allow_module_level=True)

try:
    import jsonschema
except ImportError:
    jsonschema = None  # type: ignore[assignment]

from otaman_core.observers import ROLE_PATTERN, TRIGGER_KINDS

_SCHEMAS = Path(__file__).resolve().parent.parent / "src" / "otaman_core" / "schemas"
PLATFORM_SCHEMA = _SCHEMAS / "platform-schema.yaml"


def _schema() -> dict:
    with open(PLATFORM_SCHEMA, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _observer_map_branch() -> dict:
    branches = _schema()["properties"]["observers"]["items"]["oneOf"]
    (obj,) = [b for b in branches if b.get("type") == "object"]
    return obj


def _errors(observers: object) -> list[str]:
    if jsonschema is None:
        pytest.skip("jsonschema not installed")
    doc = {
        "project": "example",
        "version": "1.0",
        "repos": [{"name": "repo-a", "path": "../repo-a", "owner": "agent-a"}],
        "observers": observers,
    }
    validator = jsonschema.Draft7Validator(_schema())
    return [e.message for e in validator.iter_errors(doc)]


def test_schema_is_itself_valid():
    if jsonschema is None:
        pytest.skip("jsonschema not installed")
    jsonschema.Draft7Validator.check_schema(_schema())


class TestDriftGuard:
    def test_schema_enum_equals_the_core_constant(self):
        """Fails if either copy gains a kind alone — the 5.5 equality, core-side."""
        enum = _observer_map_branch()["properties"]["triggers"]["items"]["enum"]
        assert tuple(enum) == TRIGGER_KINDS

    def test_map_branch_requires_only_role(self):
        """`triggers` must stay OPTIONAL — required: [role, triggers] was the defect."""
        assert _observer_map_branch()["required"] == ["role"]

    def test_the_enum_has_no_kind_outside_emittable(self):
        """Gate 5.5 against the SCHEMA, not just the constant (task 1.3 / D4).

        The drift guard above asserts enum == TRIGGER_KINDS. This asserts the stronger
        property the gate actually wants: nothing declarable is unemittable. Both are
        needed — the first catches a copy drifting, this catches both copies agreeing
        on a kind that can never fire.
        """
        from otaman_core.observers import EMITTABLE_KINDS

        enum = _observer_map_branch()["properties"]["triggers"]["items"]["enum"]
        assert set(enum) == set(EMITTABLE_KINDS)
        assert "pr" not in enum

    def test_schema_role_pattern_equals_the_core_constant(self):
        """Both branches mirror ROLE_PATTERN; a divergence splits the two validators."""
        branches = _schema()["properties"]["observers"]["items"]["oneOf"]
        (string_branch,) = [b for b in branches if b.get("type") == "string"]
        assert string_branch["pattern"] == ROLE_PATTERN
        assert _observer_map_branch()["properties"]["role"]["pattern"] == ROLE_PATTERN

    def test_empty_trigger_list_is_a_schema_error_too(self):
        """D2: [] is not absent. The JSON-schema mirror must refuse it, not just core."""
        assert _observer_map_branch()["properties"]["triggers"]["minItems"] == 1


class TestRelaxationOnly:
    """No declaration valid before this change becomes invalid (1.1's constraint)."""

    def test_map_form_still_valid(self):
        assert _errors([{"role": "cto-reviewer", "triggers": ["ci-change", "spec-change"]}]) == []

    def test_bare_string_now_valid(self):
        assert _errors(["cto-reviewer"]) == []

    def test_absent_triggers_now_valid(self):
        assert _errors([{"role": "cto-reviewer"}]) == []

    def test_mixed_forms_in_one_list_valid(self):
        assert _errors(["cto-reviewer", {"role": "security", "triggers": ["auth-change"]}]) == []

    def test_empty_triggers_refused(self):
        assert _errors([{"role": "cto-reviewer", "triggers": []}]) != []

    def test_unknown_trigger_refused(self):
        assert _errors([{"role": "cto-reviewer", "triggers": ["nope"]}]) != []

    def test_stray_key_still_refused(self):
        assert _errors([{"role": "cto-reviewer", "nope": 1}]) != []

    def test_bad_role_pattern_refused_in_both_forms(self):
        assert _errors(["CTO-Reviewer"]) != []
        assert _errors([{"role": "CTO-Reviewer"}]) != []


class TestBothValidatorsAgree:
    """The gate's defining assertion, core-side: one table, both validators.

    Each contract passing its OWN fixtures is exactly how the schema and the hook
    drifted (design D3), so these rows go through the jsonschema mirror AND the
    builtin parser and must agree on every one.
    """

    ROWS: list[tuple[object, bool]] = [
        ("cto-reviewer", True),
        ({"role": "cto-reviewer"}, True),
        ({"role": "cto-reviewer", "triggers": ["code-change", "ci-change"]}, True),
        # pr left the vocabulary in step 2/2 of observers-pr-enum-removal. The row
        # stays with a flipped expectation rather than being deleted — it is the
        # regression that proves the removal reached BOTH validators, not just one.
        ({"role": "cto-reviewer", "triggers": ["pr"]}, False),
        ({"role": "cto-reviewer", "triggers": []}, False),
        ({"role": "cto-reviewer", "triggers": ["nope"]}, False),
        ({"role": "cto-reviewer", "nope": 1}, False),
        ({"triggers": ["code-change"]}, False),
        (["cto-reviewer"], False),
        # Role-pattern rows: the asymmetry found while writing this table — the
        # schema enforced the pattern and the parser did not, so these would have
        # been accepted by one validator and refused by the other.
        ("CTO-Reviewer", False),
        ({"role": "CTO-Reviewer"}, False),
        ("9lives", False),
        ({"role": ""}, False),
        # The misspelled key. Measured against the plugin consumer before its 2.2
        # (20261210T110640): the hook took the absent-triggers branch and notified
        # on EVERY kind, so a one-character typo silently widened a narrow
        # subscription. Same class as router local-only vs local_only_classes.
        ({"role": "cto-reviewer", "trigers": ["ci-change"]}, False),
        # Defence-in-depth inputs plugin-agent carried, now screened by canon
        # before reaching their guards (20261210T112411). Kept here so the two
        # sides agree on them rather than only plugin asserting it.
        ("two words", False),
        ("agent/foo", False),
    ]

    def test_the_table_is_not_degenerate(self):
        """A pairwise table that drifted to all-accept or all-refuse asserts nothing.

        plugin-agent's catch (20261210T113339): "core accepts == hook accepts" passes
        happily if BOTH sides degenerate to refusing everything, so the pairing needs a
        guard that the table still discriminates.

        Scope, verified by sabotage rather than assumed: this guards the TABLE, not the
        code. Making the parser refuse everything leaves this test GREEN (the declared
        expectations are unchanged) and is caught by
        :meth:`test_the_correctly_spelled_key_still_scopes_narrowly` plus 18 others.
        What this one catches is someone editing the rows until they no longer
        discriminate — which would silently retire the pairing above.
        """
        accepted = [row for row, valid in self.ROWS if valid]
        refused = [row for row, valid in self.ROWS if not valid]
        assert accepted, "no accepting rows — the table cannot detect over-refusal"
        assert refused, "no refusing rows — the table cannot detect over-acceptance"

    def test_the_correctly_spelled_key_still_scopes_narrowly(self):
        """The control for the typo row: 'refuse everything' passes it and is not a fix.

        The misspelled-key row only proves something in company with this one — a
        parser that refused every map would satisfy the refusal assertion while
        destroying the feature the typo was meant to reach.
        """
        from otaman_core.observers import parse_observers

        (obs,) = parse_observers(
            {"observers": [{"role": "cto-reviewer", "triggers": ["ci-change"]}]}
        )
        assert obs.triggers == ("ci-change",)
        assert obs.matches(["ci-change"])
        assert not obs.matches(["code-change", "dockerfile-change"])
        assert _errors([{"role": "cto-reviewer", "triggers": ["ci-change"]}]) == []

    @pytest.mark.parametrize("row,valid", ROWS)
    def test_row_agrees_across_both_validators(self, row: object, valid: bool):
        from otaman_core.observers import ObserversError, parse_observers

        schema_ok = _errors([row]) == []
        try:
            parse_observers({"observers": [row]})
            builtin_ok = True
        except ObserversError:
            builtin_ok = False
        assert schema_ok == builtin_ok == valid, (
            f"row {row!r}: schema={schema_ok} builtin={builtin_ok} expected={valid}"
        )
