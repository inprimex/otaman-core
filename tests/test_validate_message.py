"""Tests for otaman_core.validate_message and .otaman marker agent field."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from otaman_core.validate_message import (
    HAND_SENDABLE_TYPES,
    MACHINE_EMITTED_TYPES,
    PRIVILEGED_TYPES,
    VALID_TYPES,
    subject_refusal,
    validate_message,
    validate_message_before_write,
    validate_message_content,
)


def _write_msg(tmp_path, frontmatter, body="## Subject: test\n"):
    p = tmp_path / "msg.md"
    p.write_text(f"---\n{frontmatter}\n---\n\n{body}", encoding="utf-8")
    return p


def _valid_fm(**overrides):
    fields = {
        "id": "20260528T120000-abc",
        "from": "core-agent",
        "to": "human",
        "type": "info",
        "timestamp": "2026-05-28T12:00:00Z",
        "priority": "normal",
    }
    fields.update(overrides)
    return "\n".join(f"{k}: {v}" for k, v in fields.items() if v is not None)


def _errors(tmp_path, frontmatter, body="## Subject: test\n"):
    errors, _ = validate_message(_write_msg(tmp_path, frontmatter, body))
    return errors


def _warnings(tmp_path, frontmatter, body="## Subject: test\n"):
    _, warnings = validate_message(_write_msg(tmp_path, frontmatter, body))
    return warnings


class TestRequiredFields:
    def test_valid_minimal_message(self, tmp_path):
        errors, warnings = validate_message(_write_msg(tmp_path, _valid_fm()))
        assert errors == []
        assert warnings == []

    def test_missing_id(self, tmp_path):
        fm = "\n".join(line for line in _valid_fm().splitlines() if not line.startswith("id:"))
        assert any("id" in e for e in _errors(tmp_path, fm))

    def test_missing_to(self, tmp_path):
        fm = "\n".join(line for line in _valid_fm().splitlines() if not line.startswith("to:"))
        assert any("to" in e for e in _errors(tmp_path, fm))

    def test_missing_subject_line(self, tmp_path):
        p = _write_msg(tmp_path, _valid_fm(), body="no subject\n")
        errors, _ = validate_message(p)
        assert any("Subject" in e for e in errors)

    def test_unknown_type(self, tmp_path):
        assert any(
            "Unknown type" in e or "type" in e.lower()
            for e in _errors(tmp_path, _valid_fm(type="not-a-type"))
        )

    def test_unknown_priority(self, tmp_path):
        assert any(
            "priority" in e.lower() for e in _errors(tmp_path, _valid_fm(priority="critical"))
        )


class TestReplyTo:
    def test_valid_agent(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(**{"reply-to": "runner-agent"}))
        )
        assert errors == []

    def test_valid_human(self, tmp_path):
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm(**{"reply-to": "human"})))
        assert errors == []

    def test_absent_ok(self, tmp_path):
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm()))
        assert errors == []

    def test_invalid_bare_name(self, tmp_path):
        assert any(
            "reply-to" in e for e in _errors(tmp_path, _valid_fm(**{"reply-to": "Romans Laptop"}))
        )

    def test_invalid_email(self, tmp_path):
        assert any(
            "reply-to" in e for e in _errors(tmp_path, _valid_fm(**{"reply-to": "foo@bar.com"}))
        )


class TestToField:
    KNOWN = {"core-agent", "cli-agent", "bridge-agent"}

    def test_to_all_broadcast(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(to="all", type="contract-change"))
        )
        assert errors == []

    def test_to_human(self, tmp_path):
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm(to="human")))
        assert errors == []

    def test_single_known_agent(self, tmp_path):
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm(to="core-agent")), self.KNOWN)
        assert errors == []

    def test_comma_list_known(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(to="core-agent, cli-agent")), self.KNOWN
        )
        assert errors == []

    def test_comma_list_unknown_flagged(self, tmp_path):
        p = _write_msg(tmp_path, _valid_fm(to="core-agent, ghost-agent"))
        errors, _ = validate_message(p, self.KNOWN)
        assert any("ghost-agent" in e for e in errors)

    def test_single_unknown_flagged(self, tmp_path):
        p = _write_msg(tmp_path, _valid_fm(to="ghost-agent"))
        errors, _ = validate_message(p, self.KNOWN)
        assert any("ghost-agent" in e for e in errors)


class TestBroadcastWhitelist:
    def test_contract_change_all_ok(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(to="all", type="contract-change"))
        )
        assert errors == []

    def test_emergency_halt_all_ok(self, tmp_path):
        """emergency-halt is privileged (F012) — from: human required to isolate the broadcast check."""  # noqa: E501
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(to="all", type="emergency-halt", **{"from": "human"}))
        )
        assert errors == []

    def test_agent_registry_change_all_ok(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(to="all", type="agent-registry-change"))
        )
        assert errors == []

    def test_lifecycle_change_all_ok(self, tmp_path):
        # program-lifecycle-states D4: audit broadcast, non-privileged (no from:human).
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(to="all", type="lifecycle-change"))
        )
        assert errors == []

    def test_spec_change_approved_all_ok(self, tmp_path):
        # tenant-defect-report B4: approve.py broadcasts spec-change-approved to: all
        # (from the human) — it must pass its own validator (was rejected, making every
        # approval audit record invalid). Privileged, so from: human like emergency-halt.
        errors, _ = validate_message(
            _write_msg(
                tmp_path, _valid_fm(to="all", type="spec-change-approved", **{"from": "human"})
            )
        )
        assert errors == []

    def test_info_all_invalid(self, tmp_path):
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm(to="all", type="info")))
        assert any("all" in e for e in errors)

    def test_task_assignment_all_invalid(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(to="all", type="task-assignment"))
        )
        assert any("all" in e for e in errors)

    def test_task_complete_all_invalid(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(to="all", type="task-complete"))
        )
        assert any("all" in e for e in errors)

    def test_targeted_info_ok(self, tmp_path):
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm(to="core-agent", type="info")))
        assert errors == []


class TestExpectsResponse:
    def test_absent_ok(self, tmp_path):
        errors, warnings = validate_message(_write_msg(tmp_path, _valid_fm()))
        assert errors == []
        assert warnings == []

    def test_true_ok(self, tmp_path):
        errors, warnings = validate_message(
            _write_msg(tmp_path, _valid_fm(**{"expects-response": "true"}))
        )
        assert errors == []

    def test_false_ok_for_non_task_assignment(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(type="question", **{"expects-response": "false"}))
        )
        assert errors == []

    def test_false_on_task_assignment_is_error(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(type="task-assignment", **{"expects-response": "false"}))
        )
        assert any("task-assignment" in e and "expects-response" in e for e in errors)

    def test_broadcast_with_expects_response_true_is_warning(self, tmp_path):
        _, warnings = validate_message(
            _write_msg(
                tmp_path,
                _valid_fm(to="all", type="contract-change", **{"expects-response": "true"}),
            )
        )
        assert any("broadcast" in w and "expects-response" in w for w in warnings)

    def test_broadcast_without_expects_response_no_warning(self, tmp_path):
        _, warnings = validate_message(
            _write_msg(tmp_path, _valid_fm(to="all", type="contract-change"))
        )
        assert warnings == []

    def test_invalid_non_boolean_is_error(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(**{"expects-response": "maybe"}))
        )
        assert any("expects-response" in e for e in errors)


class TestResponseEffort:
    def test_valid_values(self, tmp_path):
        for effort in ("XS", "S", "M", "L", "XL"):
            errors, _ = validate_message(
                _write_msg(tmp_path, _valid_fm(**{"response-effort": effort}))
            )
            assert errors == [], f"Expected no errors for response-effort: {effort}"

    def test_absent_ok(self, tmp_path):
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm()))
        assert errors == []

    def test_invalid_value_is_error(self, tmp_path):
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm(**{"response-effort": "HUGE"})))
        assert any("response-effort" in e for e in errors)

    def test_lowercase_invalid(self, tmp_path):
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm(**{"response-effort": "m"})))
        assert any("response-effort" in e for e in errors)


class TestResponseDeadline:
    def test_valid_utc_z(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(**{"response-deadline": "2026-06-04T18:00:00Z"}))
        )
        assert errors == []

    def test_valid_with_offset(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(**{"response-deadline": "2026-06-04T18:00:00+03:00"}))
        )
        assert errors == []

    def test_valid_with_fractional_seconds(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(**{"response-deadline": "2026-06-04T18:00:00.123456Z"}))
        )
        assert errors == []

    def test_absent_ok(self, tmp_path):
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm()))
        assert errors == []

    def test_no_timezone_is_error(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(**{"response-deadline": "2026-06-04T18:00:00"}))
        )
        assert any("response-deadline" in e for e in errors)

    def test_date_only_is_error(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(**{"response-deadline": "2026-06-04"}))
        )
        assert any("response-deadline" in e for e in errors)


class TestBackwardsCompatibility:
    def test_all_three_fields_valid(self, tmp_path):
        fm = _valid_fm(
            **{
                "expects-response": "true",
                "response-effort": "M",
                "response-deadline": "2026-06-04T18:00:00Z",
            }
        )
        errors, warnings = validate_message(_write_msg(tmp_path, fm))
        assert errors == []
        assert warnings == []

    def test_none_of_the_fields_valid(self, tmp_path):
        errors, warnings = validate_message(_write_msg(tmp_path, _valid_fm()))
        assert errors == []
        assert warnings == []


class TestPathField:
    """monorepo-path-ownership task 1.6 — `path:` + `repo:` validation."""

    def test_absent_ok(self, tmp_path):
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm()))
        assert errors == []

    def test_string_path_on_eligible_type_ok(self, tmp_path):
        fm = _valid_fm(
            type="task-assignment",
            repo="mono",
            path="apps/web/page.tsx",
        )
        errors, _ = validate_message(_write_msg(tmp_path, fm))
        assert errors == []

    def test_list_path_on_eligible_type_ok(self, tmp_path):
        fm = _valid_fm(
            type="contract-change",
            to="all",
            repo="mono",
            path="[apps/web/x, apps/api/y]",
        )
        errors, _ = validate_message(_write_msg(tmp_path, fm))
        assert errors == []

    def test_path_on_info_type_rejected(self, tmp_path):
        fm = _valid_fm(type="info", repo="mono", path="x.py")
        errors, _ = validate_message(_write_msg(tmp_path, fm))
        assert any("path" in e and "info" in e for e in errors)

    def test_path_without_repo_rejected(self, tmp_path):
        fm = _valid_fm(type="task-assignment", path="x.py")
        errors, _ = validate_message(_write_msg(tmp_path, fm))
        assert any("repo" in e for e in errors)

    def test_empty_string_path_rejected(self, tmp_path):
        fm = _valid_fm(type="task-assignment", repo="mono", path='""')
        errors, _ = validate_message(_write_msg(tmp_path, fm))
        assert any("path" in e for e in errors)

    def test_empty_list_path_rejected(self, tmp_path):
        fm = _valid_fm(type="task-assignment", repo="mono", path="[]")
        errors, _ = validate_message(_write_msg(tmp_path, fm))
        assert any("path" in e and "list" in e for e in errors)

    def test_non_string_in_list_rejected(self, tmp_path):
        fm = _valid_fm(type="task-assignment", repo="mono", path="[apps/x, 42]")
        errors, _ = validate_message(_write_msg(tmp_path, fm))
        assert any("path" in e for e in errors)

    def test_path_allowed_types(self, tmp_path):
        for t in ("task-assignment", "task-complete", "spec-change-request", "contract-change"):
            if t == "contract-change":
                fm = _valid_fm(type=t, to="all", repo="mono", path="x.py")
            else:
                fm = _valid_fm(type=t, repo="mono", path="x.py")
            errors, _ = validate_message(_write_msg(tmp_path, fm))
            assert errors == [], f"{t}: {errors}"


class TestNewMessageTypes:
    """Allowlist sync for types added by shipped spec changes (2026-06-07)."""

    NEW_TYPES = [
        "request-human-review",
        "human-decision",
        "outcome-estimate-requested",
        "outcome-estimates-ready",
        "outcome-cost-accepted",
        "outcome-cost-rejected",
        "outcome-status-changed",
        "solution-status-changed",
        "solution-recommendation",
        "outcome-proposal",
    ]

    def test_each_type_accepted(self, tmp_path):
        for t in self.NEW_TYPES:
            # human-decision is privileged (F012) — needs from: human, unlike the rest.
            from_field = "human" if t in PRIVILEGED_TYPES else "core-agent"
            errors, _ = validate_message(
                _write_msg(tmp_path, _valid_fm(type=t, **{"from": from_field}))
            )
            assert errors == [], f"Expected {t!r} to validate, got errors: {errors}"


class TestMarkerAgentField:
    def test_agent_field_parsed(self, tmp_path):
        from otaman_core._resolve import parse_marker_fields

        m = tmp_path / ".otaman"
        m.write_text("otaman_root: ../meta\nagent: core-agent\n")
        assert parse_marker_fields(m)["agent"] == "core-agent"

    def test_agent_field_absent_ok(self, tmp_path):
        from otaman_core._resolve import parse_marker_fields

        m = tmp_path / ".otaman"
        m.write_text("otaman_root: ../meta\n")
        assert "agent" not in parse_marker_fields(m)

    def test_agent_does_not_affect_root(self, tmp_path):
        from otaman_core._resolve import parse_marker_fields

        m = tmp_path / ".otaman"
        m.write_text("otaman_root: ../meta\nagent: bridge-agent\n")
        f = parse_marker_fields(m)
        assert f["otaman_root"] == "../meta"
        assert f["agent"] == "bridge-agent"

    def test_unknown_fields_ignored(self, tmp_path):
        from otaman_core._resolve import parse_marker_fields

        m = tmp_path / ".otaman"
        m.write_text("otaman_root: ../meta\nfuture_field: value\n")
        assert "future_field" not in parse_marker_fields(m)


class TestPrivilegedTypes:
    """F012: privileged types (assert a human decision) require from: human."""

    def test_all_privileged_types_covered(self):
        assert PRIVILEGED_TYPES == {
            "human-decision",
            "spec-change-approved",
            "spec-change-rejected",
            "emergency-halt",
        }

    @pytest.mark.parametrize("ptype", sorted(PRIVILEGED_TYPES))
    def test_privileged_type_from_agent_rejected(self, tmp_path, ptype):
        errors = _errors(tmp_path, _valid_fm(type=ptype, **{"from": "core-agent"}))
        assert any("privileged" in e for e in errors), errors

    @pytest.mark.parametrize("ptype", sorted(PRIVILEGED_TYPES))
    def test_privileged_type_from_human_accepted(self, tmp_path, ptype):
        errors = _errors(tmp_path, _valid_fm(type=ptype, **{"from": "human"}))
        assert not any("privileged" in e for e in errors), errors

    def test_privileged_type_from_spoofed_human_lookalike_rejected(self, tmp_path):
        """from: 'Human' / 'human-agent' etc. must not satisfy the check."""
        errors = _errors(tmp_path, _valid_fm(type="spec-change-approved", **{"from": "Human"}))
        assert any("privileged" in e for e in errors), errors

    def test_non_privileged_type_unaffected(self, tmp_path):
        errors = _errors(tmp_path, _valid_fm(type="info", **{"from": "core-agent"}))
        assert errors == []


class TestValidateMessageContent:
    """validate_message_content is the pre-write core validate_message() wraps."""

    def test_matches_file_based_validation(self, tmp_path):
        fm = _valid_fm(type="spec-change-approved", **{"from": "core-agent"})
        content = f"---\n{fm}\n---\n\n## Subject: test\n"
        content_errors, content_warnings = validate_message_content(content)
        file_errors, file_warnings = validate_message(_write_msg(tmp_path, fm))
        assert content_errors == file_errors
        assert content_warnings == file_warnings

    def test_valid_content_no_file_needed(self):
        fm = _valid_fm()
        content = f"---\n{fm}\n---\n\n## Subject: test\n"
        errors, warnings = validate_message_content(content)
        assert errors == []
        assert warnings == []


class TestStdinMode:
    """main() --stdin: the hook-facing entry point for pre-write validation."""

    def _run_stdin(self, content: str, cwd: Path) -> tuple[int, str]:
        import contextlib
        import io

        from otaman_core.validate_message import main

        old_argv = sys.argv
        old_stdin = sys.stdin
        old_cwd = Path.cwd()
        sys.argv = ["validate-message.py", "--stdin"]
        sys.stdin = io.StringIO(content)
        stderr = io.StringIO()
        os.chdir(cwd)
        try:
            with contextlib.redirect_stderr(stderr):
                code = main()
        finally:
            sys.argv = old_argv
            sys.stdin = old_stdin
            os.chdir(old_cwd)
        return code, stderr.getvalue()

    def test_forged_privileged_message_rejected(self, tmp_path):
        fm = _valid_fm(type="spec-change-approved", **{"from": "core-agent"})
        content = f"---\n{fm}\n---\n\n## Subject: test\n"
        code, stderr = self._run_stdin(content, tmp_path)
        assert code == 1
        assert "privileged" in stderr

    def test_legitimate_privileged_message_accepted(self, tmp_path):
        fm = _valid_fm(type="spec-change-approved", **{"from": "human"})
        content = f"---\n{fm}\n---\n\n## Subject: test\n"
        code, _ = self._run_stdin(content, tmp_path)
        assert code == 0

    def test_ordinary_message_accepted(self, tmp_path):
        content = f"---\n{_valid_fm()}\n---\n\n## Subject: test\n"
        code, _ = self._run_stdin(content, tmp_path)
        assert code == 0


class TestValidateBeforeWrite:
    """bus-writer-self-validation 1.1: the write-time library gate (errors-only)."""

    def _content(self, **fm):
        return f"---\n{_valid_fm(**fm)}\n---\n\n## Subject: test\n"

    def test_valid_message_returns_no_errors(self):
        assert validate_message_before_write(self._content()) == []

    def test_invalid_message_returns_blocking_errors(self):
        # missing required 'type' → a blocking error, so the writer must refuse
        fm = "\n".join(line for line in _valid_fm().splitlines() if not line.startswith("type:"))
        content = f"---\n{fm}\n---\n\n## Subject: test\n"
        errs = validate_message_before_write(content)
        assert errs and any("type" in e for e in errs)

    def test_broadcast_gate_shared_with_file_validator(self):
        # same rules as validate_message: info to:all is refused at write time too
        errs = validate_message_before_write(self._content(to="all", type="info"))
        assert any("all" in e for e in errs)

    def test_approved_broadcast_passes_write_gate(self):
        # B4 fix visible through the write gate: spec-change-approved to:all from human
        errs = validate_message_before_write(
            self._content(to="all", type="spec-change-approved", **{"from": "human"})
        )
        assert errs == []

    def test_returns_only_errors_not_warnings(self):
        # a message that is warn-worthy but not error-worthy writes clean (errors == [])
        errs = validate_message_before_write(self._content())
        assert isinstance(errs, list)
        # parity: the errors match validate_message_content's error channel
        content = self._content()
        assert errs == validate_message_content(content)[0]


class TestGateWaivedField:
    """spec-gate-hardening 1.5: x-gate-waived is a known, validated optional field."""

    def test_valid_slug_accepted(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(**{"x-gate-waived": "no-valid-approval"}))
        )
        assert errors == []

    def test_absent_is_fine(self, tmp_path):
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm()))
        assert errors == []

    def test_empty_treated_as_absent(self, tmp_path):
        # a bare `x-gate-waived:` parses to null → treated as absent (no error),
        # consistent with how reply-to/priority handle empty optional fields
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm(**{"x-gate-waived": ""})))
        assert errors == []

    def test_non_slug_rejected(self, tmp_path):
        assert any(
            "x-gate-waived" in e
            for e in _errors(tmp_path, _valid_fm(**{"x-gate-waived": "Not A Slug!"}))
        )

    def test_admitted_by_write_gate(self):
        # the reason 1.5 lands first: the pre-write gate must ADMIT this field
        content = (
            "---\n"
            + _valid_fm(**{"x-gate-waived": "archiving-unapproved-change"})
            + "\n---\n\n## Subject: test\n"
        )
        assert validate_message_before_write(content) == []


class TestSpecApprovalPendingType:
    """spec-gate-hardening 1.4: spec-approval-pending is a known to:human triage type."""

    def test_valid_to_human(self, tmp_path):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(to="human", type="spec-approval-pending"))
        )
        assert errors == []

    def test_passes_write_gate(self):
        content = (
            "---\n"
            + _valid_fm(to="human", type="spec-approval-pending")
            + "\n---\n\n## Subject: awaiting approval\n"
        )
        assert validate_message_before_write(content) == []

    def test_not_a_broadcast(self, tmp_path):
        # it's a targeted item, never to: all
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(to="all", type="spec-approval-pending"))
        )
        assert any("all" in e for e in errors)


class TestAnnounceType:
    """bus-writer-self-validation option-b: announce is a non-privileged broadcast."""

    def test_announce_to_all_ok(self, tmp_path):
        # non-privileged: any agent may emit it (no from: human required)
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm(to="all", type="announce")))
        assert errors == []

    def test_announce_targeted_ok(self, tmp_path):
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm(to="human", type="announce")))
        assert errors == []

    def test_announce_passes_write_gate(self):
        content = "---\n" + _valid_fm(to="all", type="announce") + "\n---\n\n## Subject: notice\n"
        assert validate_message_before_write(content) == []

    def test_task_complete_to_all_still_refused(self, tmp_path):
        # the flip side of the ruling: non-broadcast to:all stays hard-refused
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(to="all", type="task-complete"))
        )
        assert any("all" in e for e in errors)


class TestDecisionRequired:
    """delivery-authorization-envelope 1.1 — the loud-halt message type."""

    def _fm(
        self,
        *,
        decision="need a ruling on the schema-migration class",
        blocks="task 2.1 of delivery-authorization-envelope",
        unblock="Roman approves or declines the class",
        frm="core-agent",
    ):
        base = _valid_fm(type="decision-required", **{"from": frm})
        extra = []
        if decision is not None:
            extra.append(f"decision: {decision}")
        if blocks is not None:
            extra.append(f"blocks: {blocks}")
        if unblock is not None:
            extra.append(f"unblock-condition: {unblock}")
        return base + ("\n" + "\n".join(extra) if extra else "")

    def test_decision_required_is_a_valid_type(self):
        from otaman_core.validate_message import VALID_TYPES

        assert "decision-required" in VALID_TYPES

    def test_valid_decision_required_passes(self, tmp_path):
        assert _errors(tmp_path, self._fm()) == []

    def test_an_ordinary_agent_may_emit_it_not_privileged(self, tmp_path):
        # it ASKS for a decision, it does not ASSERT one — so it is not F012-privileged
        assert _errors(tmp_path, self._fm(frm="core-agent")) == []

    def test_missing_decision_is_refused(self, tmp_path):
        assert any("'decision'" in e for e in _errors(tmp_path, self._fm(decision=None)))

    def test_missing_blocks_is_refused(self, tmp_path):
        assert any("'blocks'" in e for e in _errors(tmp_path, self._fm(blocks=None)))

    def test_missing_unblock_condition_is_refused(self, tmp_path):
        assert any("'unblock-condition'" in e for e in _errors(tmp_path, self._fm(unblock=None)))

    def test_empty_field_is_refused(self, tmp_path):
        assert any("'decision'" in e for e in _errors(tmp_path, self._fm(decision="   ")))


class TestSecurityGateReport:
    """security-gates-hook-c 1.6 — Hook C's result-record message type."""

    def test_is_a_valid_type(self):
        from otaman_core.validate_message import VALID_TYPES

        assert "security-gate-report" in VALID_TYPES

    def test_valid_report_message_passes(self, tmp_path):
        fm = _valid_fm(type="security-gate-report", **{"from": "plugin-agent"})
        assert _errors(tmp_path, fm) == []

    def test_not_privileged_any_agent_may_emit(self, tmp_path):
        # it reports tool results, it asserts no human decision — not F012-privileged
        fm = _valid_fm(type="security-gate-report", **{"from": "cli-agent"})
        assert _errors(tmp_path, fm) == []

    def test_not_a_broadcast_type(self, tmp_path):
        fm = _valid_fm(type="security-gate-report", to="all", **{"from": "plugin-agent"})
        assert _errors(tmp_path, fm)  # to: all is refused for a non-broadcast type


class TestTimestampValue:
    """cli #234 — an empty/malformed timestamp must be refused, not just present."""

    def test_empty_timestamp_refused(self, tmp_path):
        assert any("timestamp" in e for e in _errors(tmp_path, _valid_fm(timestamp="")))

    def test_malformed_timestamp_refused(self, tmp_path):
        assert any("timestamp" in e for e in _errors(tmp_path, _valid_fm(timestamp="junk")))

    def test_fractional_second_timestamp_accepted(self, tmp_path):
        assert _errors(tmp_path, _valid_fm(timestamp="2026-10-01T14:21:30.238843+00:00")) == []


class TestHandSendableClassification:
    """HAND_SENDABLE / MACHINE_EMITTED single-home (spec-agent ruling 2026-10-03).

    cli's `otaman send` allow-list was a drifting second copy; `decision-required` fell out
    and the never-block duty became unperformable. Core now owns the classification; these
    pin the partition so a new type can't silently fall into a gap.
    """

    def test_partition_is_exhaustive_and_disjoint(self):
        # every valid type is exactly one of: privileged, machine-emitted, hand-sendable
        assert PRIVILEGED_TYPES | MACHINE_EMITTED_TYPES | HAND_SENDABLE_TYPES == frozenset(
            VALID_TYPES
        )
        assert PRIVILEGED_TYPES.isdisjoint(MACHINE_EMITTED_TYPES)
        assert PRIVILEGED_TYPES.isdisjoint(HAND_SENDABLE_TYPES)
        assert MACHINE_EMITTED_TYPES.isdisjoint(HAND_SENDABLE_TYPES)

    def test_machine_emitted_are_all_valid_and_unprivileged(self):
        assert MACHINE_EMITTED_TYPES <= frozenset(VALID_TYPES)
        assert MACHINE_EMITTED_TYPES.isdisjoint(PRIVILEGED_TYPES)

    def test_decision_required_is_hand_sendable(self):
        # the incident: it was valid in core but missing from the send list, so the
        # never-block duty could not be performed. It MUST be hand-sendable.
        assert "decision-required" in HAND_SENDABLE_TYPES

    def test_hand_sendable_holds_the_core_conversational_types(self):
        for t in ("info", "question", "task-assignment", "task-complete", "proposal"):
            assert t in HAND_SENDABLE_TYPES

    def test_machine_lifecycle_types_are_not_hand_sendable(self):
        for t in ("outcome-status-changed", "solution-status-changed", "post-commit-review"):
            assert t in MACHINE_EMITTED_TYPES
            assert t not in HAND_SENDABLE_TYPES

    def test_privileged_types_are_not_hand_sendable(self):
        # a human-decision/approval is never hand-sent via `otaman send` (F012)
        assert PRIVILEGED_TYPES.isdisjoint(HAND_SENDABLE_TYPES)


class TestCCRecipientsAreValidatedToo:
    """`cc:` is the recipient rule applied to the field it was never extended to.

    Reported by cli-agent (20261210T142444) from their own typo: `otaman send
    --cc spec-azgent` reported "CC copies: 3 written" and wrote a file addressed to
    an identity no `otaman check` runs as. It validated because each CC copy carries
    the REAL primary in `to:`, so the bad name in `cc:` was never looked at.
    """

    KNOWN = {"core-agent", "spec-agent", "plugin-agent", "cli-agent"}

    def _msg(self, cc_line: str) -> str:
        return (
            "---\n"
            "id: 20261210T142322-x\n"
            "from: cli-agent\n"
            "to: core-agent\n"
            f"{cc_line}"
            "priority: normal\n"
            "type: question\n"
            "timestamp: 2026-12-10T14:23:22+00:00\n"
            "status: pending\n"
            "---\n\n## Subject: test\n\nbody\n"
        )

    def _errors(self, cc_line: str) -> list[str]:
        return validate_message_content(self._msg(cc_line), known_agents=self.KNOWN)[0]

    def test_an_unknown_cc_name_is_refused(self):
        errs = self._errors("cc: [spec-azgent, spec-agent]\n")
        assert any("spec-azgent" in e for e in errs)

    def test_the_refusal_says_why_it_matters(self):
        """A name is not enough: the operator must know the copy is undeliverable."""
        (err,) = [e for e in self._errors("cc: [nope-agent]\n") if "nope-agent" in e]
        assert "undeliverable" in err
        assert "otaman check" in err

    def test_the_scalar_form_is_checked_too(self):
        assert any("spec-azgent" in e for e in self._errors("cc: spec-azgent\n"))

    def test_human_stays_legal_in_cc(self):
        """routing_rules fan-out and outcome-proposals CC human; it is not an agent."""
        assert self._errors("cc: [human]\n") == []

    def test_a_clean_cc_list_passes(self):
        assert self._errors("cc: [spec-agent, plugin-agent]\n") == []

    def test_an_absent_cc_passes(self):
        assert self._errors("") == []

    def test_to_is_still_checked(self):
        """The control: the rule this extends must keep working."""
        msg = self._msg("cc: [spec-agent]\n").replace("to: core-agent", "to: core-azgent")
        errs = validate_message_content(msg, known_agents=self.KNOWN)[0]
        assert any("core-azgent" in e for e in errs)

    def test_no_known_agents_means_no_recipient_check_at_all(self):
        """Unchanged behaviour: the check is gated on a roster being supplied."""
        assert validate_message_content(self._msg("cc: [spec-azgent]\n"))[0] == []


class TestTheRecipientExemptionHasONEHome:
    """`("human", "all")` was inlined twice, ten lines apart (cli-agent, 20261210T145426).

    core #142 extended the roster check to `cc:` and added the second copy — in the
    same commit that de-duplicated the string-or-list parse. Collapsed while the
    second copy was one commit old.
    """

    def test_the_module_spells_the_exemption_once(self):
        """The literal shape of the rule. Two copies pass every behavioural test."""
        import ast
        import inspect

        from otaman_core import validate_message

        src = inspect.getsource(validate_message)
        tree = ast.parse(src)
        # Count tuple literals that ARE the exemption set, excluding the constant's
        # own assignment. AST rather than grep: a docstring naming the pair is prose,
        # not a restatement, and only the AST tells them apart.
        # Collect the constant's OWN tuple by identity — `continue` inside ast.walk
        # does not prune children, so the definition would count itself. (It did,
        # on the first run of this test.)
        own: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(getattr(t, "id", None) == "NON_AGENT_RECIPIENTS" for t in targets):
                    for child in ast.walk(node):
                        own.add(id(child))
        inline = 0
        for node in ast.walk(tree):
            if id(node) in own:
                continue
            if isinstance(node, ast.Tuple):
                values = [getattr(e, "value", None) for e in node.elts]
                if sorted(v for v in values if isinstance(v, str)) == ["all", "human"]:
                    inline += 1
        assert inline == 0, (
            f"{inline} inline copy/copies of the recipient exemption — use NON_AGENT_RECIPIENTS"
        )

    def test_both_paths_honour_it(self):
        """Behaviour, not just shape: the exemption applies to `to:` AND `cc:`."""
        known = {"core-agent", "spec-agent"}
        for field, line in (
            ("to", "to: human\ncc: [spec-agent]\n"),
            ("cc", "to: core-agent\ncc: [human]\n"),
        ):
            msg = (
                "---\nid: 20261210T145426-x\nfrom: cli-agent\n"
                f"{line}"
                "priority: normal\ntype: question\n"
                "timestamp: 2026-12-10T14:54:26+00:00\nstatus: pending\n"
                "---\n\n## Subject: test\n\nbody\n"
            )
            errors, _ = validate_message_content(msg, known_agents=known)
            assert errors == [], f"{field}: human should be exempt, got {errors}"

    def test_the_constant_is_what_both_checks_read(self):
        from otaman_core.validate_message import NON_AGENT_RECIPIENTS

        assert set(NON_AGENT_RECIPIENTS) == {"human", "all"}


class TestZeroMessagesIsNotAPass:
    """`--all` over a directory with no messages must NOT exit 0.

    no-silent-success clause 2: an unperformed check never renders OK. The text
    was already honest ("No message files found.") but the exit code was 0, which
    is indistinguishable from "every message is valid" — so a CI job or script
    gating on this passed having validated nothing.

    Same shape as cli-agent's `otaman doctor --json` report (20261226T052625):
    22 of 58 checks silently skipped, 3 real FAILs hidden, and the run still
    looked like a report. Theirs was worse — a flag read as a directory — but the
    family is one: a run that checked nothing reporting success.

    Safe to return non-zero: measured 2026-12-26, every consumer in the fleet
    uses the library entry points and nothing invokes this CLI path.
    """

    def _run(self, cwd: Path) -> subprocess.CompletedProcess[str]:
        src = Path(__file__).resolve().parents[1] / "src"
        return subprocess.run(
            [sys.executable, "-m", "otaman_core.validate_message", ".", "--all"],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=cwd,
            env={**os.environ, "PYTHONPATH": str(src)},
            stdin=subprocess.DEVNULL,
        )

    def test_an_empty_bus_directory_is_refused(self, tmp_path: Path) -> None:
        (tmp_path / ".agents" / "bus" / "active").mkdir(parents=True)
        proc = self._run(tmp_path)
        assert proc.returncode != 0, (
            "zero messages validated exited 0, which a gating script reads as "
            f"'all valid'. Output: {(proc.stdout + proc.stderr)[:200]!r}"
        )
        assert "nothing was validated" in (proc.stdout + proc.stderr), (
            "the refusal must say that nothing was checked, not merely that no "
            "files were found — the reader needs to know the verdict is vacuous"
        )

    def test_one_valid_message_still_passes_and_states_the_count(self, tmp_path: Path) -> None:
        """Guard the other side: the refusal must not swallow the success path.

        The count in the output is the clause-2 half that was already correct —
        "All 1 message(s) valid" says how many, so a pass cannot be vacuous.
        """
        active = tmp_path / ".agents" / "bus" / "active"
        active.mkdir(parents=True)
        (active / "20261226T000000-core-agent-to-cli-agent-probe.md").write_text(
            "---\n"
            "id: 20261226T000000-core-agent-to-cli-agent-probe\n"
            "from: core-agent\n"
            "to: cli-agent\n"
            "type: info\n"
            "timestamp: 2026-12-26T00:00:00+00:00\n"
            "---\n\n"
            "## Subject: probe\n\nbody\n",
            encoding="utf-8",
        )
        proc = self._run(tmp_path)
        assert proc.returncode == 0, (proc.stdout + proc.stderr)[:300]
        assert "1 message" in proc.stdout, (
            f"a pass must state the count it validated: {proc.stdout[:200]!r}"
        )


class TestSubjectRefusesAnIndentedCliErrorMarker:
    """hcc/subject-guard: cli's `[!]` splice, distinguished from prose about it.

    `otaman_cli/ui.py:82` prints `f"  {RED}[!]{RESET} {msg}"`, so a cli refusal
    carries two leading spaces and the indentation travels into a spliced
    subject. Measured over 2637 distinct live subjects: 5 contain `[!]`, of
    which 3 are splices (all indented) and 2 are legitimate subjects discussing
    the marker (both single-spaced) — including cli-agent's own message carrying
    the ui.py citation. A bare substring check refuses the bug reports.
    """

    def test_it_refuses_the_three_real_splices(self) -> None:
        for subject in (
            "Two   [!] Change name required",
            "step 2/2 blocked on two premises:   [!] Unknown runner subcommand: status",
            "dfs 2.2 needs   [!] Change name required",
        ):
            reason = subject_refusal(subject)
            assert reason is not None, subject
            assert "[!]" in reason

    def test_it_ALLOWS_prose_that_quotes_the_marker_inline(self) -> None:
        """The guard must not block the reports that fix it."""
        for subject in (
            "Confirming the fact your fix needs: [!] is cli UI.error prefix at ui.py:82",
            "Measured your double-space proposal, the [!] marker catches 6 of 6 splices",
        ):
            assert subject_refusal(subject) is None, subject

    def test_a_tab_before_the_marker_is_also_output(self) -> None:
        assert subject_refusal("blocked:\t\t[!] Change name required") is not None


class TestCritiqueResultType:
    """spec-proposal-gate: critic agent -> proposer + human queue."""

    TYPE = "spec-proposal-critique-result"

    @pytest.mark.parametrize("to", ["cli-agent", "human"])
    def test_a_critic_agent_can_write_it(self, tmp_path, to):
        errors, _ = validate_message(
            _write_msg(tmp_path, _valid_fm(type=self.TYPE, to=to, **{"from": "web-agent"}))
        )
        assert errors == []

    def test_written_by_the_critique_command_not_by_hand(self):
        assert self.TYPE in MACHINE_EMITTED_TYPES
        assert self.TYPE not in HAND_SENDABLE_TYPES
        assert self.TYPE not in PRIVILEGED_TYPES

    def test_never_broadcast(self, tmp_path):
        errors, _ = validate_message(_write_msg(tmp_path, _valid_fm(type=self.TYPE, to="all")))
        assert any("must not use 'to: all'" in e for e in errors)
