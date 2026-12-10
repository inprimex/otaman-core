"""The canonical observers shape (observers-schema-ratification 1.1-1.2, 4.1).

The three measured rows from the proposal are mandatory members of the shared
table (spec 5.1/5.2): the flat form that was schema-invalid-and-hook-honoured,
the map form that was schema-valid-and-hook-refused, and pmeets' production
declaration (deploy 20261008T090603) that produced five recipients instead of one.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

from otaman_core.observers import (
    EMITTABLE_KINDS,
    PENDING_REMOVAL,
    TRIGGER_KINDS,
    Observer,
    ObserversError,
    parse_observer,
    parse_observers,
    unemittable,
)


class TestCanonicalShape:
    def test_bare_string_is_sugar_for_role_map(self):
        """The row that was schema-INVALID and hook-honoured before this change."""
        (obs,) = parse_observers({"observers": ["cto-reviewer"]})
        assert obs == Observer(role="cto-reviewer", triggers=EMITTABLE_KINDS)

    def test_role_with_triggers_map_is_valid(self):
        """The row that was schema-VALID and hook-REFUSED before this change."""
        (obs,) = parse_observers(
            {"observers": [{"role": "cto-reviewer", "triggers": ["code-change", "ci-change"]}]}
        )
        assert obs.role == "cto-reviewer"
        assert obs.triggers == ("code-change", "ci-change")

    def test_absent_triggers_equals_bare_string_form(self):
        """D2: the sugar is only truthful if both forms carry identical meaning."""
        (flat,) = parse_observers({"observers": ["cto-reviewer"]})
        (expanded,) = parse_observers({"observers": [{"role": "cto-reviewer"}]})
        assert flat == expanded

    def test_explicitly_empty_triggers_is_refused(self):
        with pytest.raises(ObserversError, match="empty list"):
            parse_observers({"observers": [{"role": "cto-reviewer", "triggers": []}]})

    def test_empty_refusal_names_the_remedy(self):
        """A refusal that does not say what to write instead just relocates the puzzle."""
        with pytest.raises(ObserversError, match="Omit 'triggers' entirely"):
            parse_observer({"role": "reviewer", "triggers": []})

    def test_absent_observers_block_yields_none(self):
        assert parse_observers({}) == ()

    def test_unknown_key_is_refused(self):
        with pytest.raises(ObserversError, match=r"unknown key\(s\) \['role s'\]"):
            parse_observer({"role": "reviewer", "role s": 1})

    def test_unknown_trigger_kind_is_refused_naming_known(self):
        with pytest.raises(ObserversError, match="unknown kind"):
            parse_observer({"role": "reviewer", "triggers": ["prr"]})

    def test_neither_string_nor_map_is_refused_loudly(self):
        with pytest.raises(ObserversError, match="must be a role name"):
            parse_observer(["cto-reviewer"])

    def test_missing_role_is_refused(self):
        with pytest.raises(ObserversError, match="missing required field 'role'"):
            parse_observer({"triggers": ["code-change"]})

    def test_role_pattern_is_enforced_in_both_forms(self):
        """Found by the shared table: the schema enforced this and the parser did not."""
        for bad in ("CTO-Reviewer", "9lives", "-leading"):
            with pytest.raises(ObserversError, match="must match"):
                parse_observer(bad)
            with pytest.raises(ObserversError, match="must match"):
                parse_observer({"role": bad})

    def test_observers_must_be_a_list(self):
        with pytest.raises(ObserversError, match="must be a list"):
            parse_observers({"observers": {"role": "reviewer"}})


class TestScoping:
    def test_scoped_observer_is_not_matched_by_other_kinds(self):
        """Spec: trigger scoping actually scopes."""
        obs = parse_observer({"role": "reviewer", "triggers": ["ci-change"]})
        assert not obs.matches(["code-change"])
        assert obs.matches(["code-change", "ci-change"])

    def test_absent_triggers_matches_every_emittable_kind(self):
        obs = parse_observer("reviewer")
        for kind in EMITTABLE_KINDS:
            assert obs.matches([kind]), kind

    def test_pmeets_production_declaration_resolves_to_one_recipient(self):
        """deploy 20261008T090603 — the 20261008T090540 incident shape (five, not one)."""
        observers = parse_observers(
            {
                "observers": [
                    {"role": "pmeets-reviewer", "triggers": ["spec-change"]},
                    "cto-reviewer",
                    {"role": "security", "triggers": ["auth-change"]},
                    {"role": "infra", "triggers": ["infra-change"]},
                    {"role": "ci", "triggers": ["ci-change"]},
                ]
            }
        )
        matched = [o.role for o in observers if o.matches(["spec-change"])]
        assert matched == ["pmeets-reviewer", "cto-reviewer"]
        scoped = [o.role for o in observers if o.matches(["dockerfile-change"])]
        assert scoped == ["cto-reviewer"]


class TestVocabulary:
    def test_emittable_excludes_pending_removal(self):
        assert "pr" not in EMITTABLE_KINDS
        assert "pr" in TRIGGER_KINDS
        assert set(TRIGGER_KINDS) - set(EMITTABLE_KINDS) == set(PENDING_REMOVAL)

    def test_emittable_is_the_eight_kinds_the_consumer_derives(self):
        """post-commit-hook.sh:54-98, measured by plugin-agent 20261210T102626."""
        assert set(EMITTABLE_KINDS) == {
            "spec-change",
            "architecture-change",
            "dependency-update",
            "auth-change",
            "infra-change",
            "dockerfile-change",
            "ci-change",
            "code-change",
        }

    def test_declared_unemittable_kind_is_surfaced_not_silent(self):
        """D4/D5: pr still validates, but doctor must be able to say it can never fire."""
        observers = parse_observers({"observers": [{"role": "reviewer", "triggers": ["pr"]}]})
        assert unemittable(observers) == ("pr",)
        assert unemittable(parse_observers({"observers": ["reviewer"]})) == ()


class TestShellSurface:
    """plugin-agent 20261210T102626 asked for a form bash can read without a copy."""

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "otaman_core.observers", *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_triggers_flag_prints_emittable_one_per_line(self):
        out = self._run("--triggers")
        assert out.returncode == 0
        assert out.stdout.split() == list(EMITTABLE_KINDS)

    def test_declarable_flag_includes_pending_removal(self):
        out = self._run("--triggers-declarable")
        assert out.returncode == 0
        assert out.stdout.split() == list(TRIGGER_KINDS)

    def test_bad_usage_exits_nonzero_with_usage_on_stderr(self):
        out = self._run("--nope")
        assert out.returncode == 2
        assert "usage:" in out.stderr
