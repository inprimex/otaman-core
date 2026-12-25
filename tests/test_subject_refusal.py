"""The subject rule, single-homed here so both transports inherit it.

cli #349 shipped it for bash `otaman send`; plugin #155 shipped it again for the
MCP transport, deferring to cli's thresholds rather than re-deriving them. Two
implementations of one rule is the two-consumer case (cli-agent and core-agent
agreed core is the right home, 20261225T153911), so it lives in
`otaman_core.validate_message` and both delete their copies.

The gap that made it urgent: `otaman send` refused a spliced subject while
`otaman_send` over MCP did not — the guard covered the transport that was already
being careful and missed the convenient one.
"""

from __future__ import annotations

import pytest

from otaman_core.validate_message import (
    SUBJECT_MAX_LEN,
    subject_refusal,
    validate_message_content,
)

FRONTMATTER = """---
id: 20261225T120000-core-agent-to-cli-agent-probe
from: core-agent
to: cli-agent
type: info
timestamp: 2026-12-25T12:00:00+00:00
---

"""


def _message(subject_block: str) -> str:
    return FRONTMATTER + subject_block


class TestSubjectRefusal:
    def test_a_normal_subject_is_accepted(self) -> None:
        assert subject_refusal("Step 2.2 is blocked on the schema gap") is None

    def test_the_longest_real_subject_on_the_bus_is_accepted(self) -> None:
        """291 was the measured maximum across 11,018 live messages."""
        assert subject_refusal("x" * 291) is None

    def test_a_newline_is_refused(self) -> None:
        r = subject_refusal("a subject\nand command output")
        assert r is not None and "newline" in r

    def test_a_carriage_return_is_refused(self) -> None:
        assert subject_refusal("a subject\rtail") is not None

    def test_over_the_limit_is_refused_and_the_boundary_is_inclusive(self) -> None:
        assert subject_refusal("x" * SUBJECT_MAX_LEN) is None
        r = subject_refusal("x" * (SUBJECT_MAX_LEN + 1))
        assert r is not None and str(SUBJECT_MAX_LEN + 1) in r

    @pytest.mark.parametrize(
        "subject",
        [
            "Usage: otaman complete <change-name> --tasks",
            "usage:  otaman send",
            "...required USAGE: OTAMAN complete",
        ],
    )
    def test_a_usage_banner_is_refused_case_insensitively(self, subject: str) -> None:
        r = subject_refusal(subject)
        assert r is not None and "usage banner" in r

    def test_the_word_usage_alone_is_not_a_banner(self) -> None:
        """Calibration matters: a subject ABOUT usage must still send."""
        assert subject_refusal("clarifying the usage of answers_trackers") is None
        assert subject_refusal("usage is up 4% this month") is None


class TestThresholdProvenance:
    def test_the_limit_is_clis_measured_value_not_a_round_guess(self) -> None:
        """plugin #155 deferred to this number rather than re-deriving it; if it
        moves, both consumers' pinned agreement tests must move with it."""
        assert SUBJECT_MAX_LEN == 400


class TestRenderedMessageEnforcement:
    """validate_message_content sees rendered markdown, not the raw string.

    A newline in the subject is indistinguishable from the body starting, so the
    rendered-form check is the CONTINUATION LINE. Measured before adopting:
    11,009 of 11,018 live messages put a blank line after the heading, and all 9
    that do not are the defect — six with command output spliced in, three with a
    multi-line subject. Zero false positives.
    """

    def test_the_canonical_shape_validates(self) -> None:
        errors, _ = validate_message_content(_message("## Subject: A normal subject\n\nBody.\n"))
        assert [e for e in errors if "subject" in e.lower()] == []

    def test_a_continuation_line_is_refused(self) -> None:
        errors, _ = validate_message_content(
            _message("## Subject: Two change-name required\n      Usage: otaman complete\n")
        )
        assert any("is not blank" in e for e in errors), errors

    def test_a_usage_banner_on_the_heading_line_is_refused(self) -> None:
        errors, _ = validate_message_content(
            _message("## Subject: Usage: otaman complete --tasks\n\nBody.\n")
        )
        assert any("usage banner" in e for e in errors), errors

    def test_an_over_long_heading_is_refused(self) -> None:
        errors, _ = validate_message_content(
            _message(f"## Subject: {'x' * (SUBJECT_MAX_LEN + 1)}\n\nBody.\n")
        )
        assert any("characters" in e for e in errors), errors

    def test_a_missing_subject_still_reports_the_original_error(self) -> None:
        errors, _ = validate_message_content(_message("No heading here.\n"))
        assert any("Missing '## Subject:' line" in e for e in errors), errors

    def test_the_subject_may_be_the_last_line(self) -> None:
        """A bodyless message must not be refused for having no line after."""
        errors, _ = validate_message_content(_message("## Subject: Terse but valid\n"))
        assert [e for e in errors if "subject" in e.lower()] == []
