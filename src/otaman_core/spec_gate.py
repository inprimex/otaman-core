"""Stage-1 deterministic proposal gate + critic cost telemetry (JTBD-57 1.1/1.4).

The constitutional gate's *deterministic* half (Hook A, D5/D6): a free, always-on
lint that scores a spec-change-request 0-100 and returns findings — front-matter
schema, resolvable JTBD ids / citations, a secret scan on the body
(gitleaks-lite), no TBD/TODO in critical fields, and ``affected_repos`` resolving
against ``platform.yaml``. It runs synchronously at propose-time (failures return
to the proposer immediately) and on spec-change-request messages.

Comment-never-block (D1): this module only produces a score + findings; it never
refuses a proposal. Stage 2 (the fresh-session Constitutional critic) is a plugin
skill (1.2) and the console/status surfaces are cli (1.3) — they consume the
:class:`LintResult` shape defined here. :func:`record_critic_cost` (1.4) is the
per-critic-invocation cost telemetry that rides the platform usage plumbing (D6).
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from otaman_core._resolve import find_maestro_root
from otaman_core.citations import check_citations
from otaman_core.outcome_link import (
    OUTCOME_ID_RE,
    outcome_ref,
    read_outcomes,
    register_files,
)
from otaman_core.scr_template import SECTION_KEYS, section_bodies
from otaman_core.spec_lifecycle import OUTCOME_REQUIRED_STAGE, STAGES, stage_index

# ---------------------------------------------------------------------------
# 1.1 — deterministic lint + 0-100 score


@dataclass(frozen=True)
class LintFinding:
    """One deterministic-lint finding.

    ``level`` is ``"error"``, ``"warn"`` or ``"info"``; ``"info"`` says what was not
    checked and does not change the score.
    """

    code: str
    level: str
    message: str
    field: str | None = None


#: Score tiers, highest first — the five tiers reviewers triage by (D5).
SCORE_TIERS: tuple[tuple[int, str], ...] = (
    (90, "excellent"),
    (75, "strong"),
    (50, "adequate"),
    (25, "weak"),
    (0, "failing"),
)

#: Fields a proposal must carry (spec-agent ruling A 20261001T205124 — the linter
#: meets the corpus where it is): the seven decision-grade SCR sections (presence +
#: non-placeholder, exactly what authors write) plus the derived ``title`` /
#: ``outcome`` / ``affected_repos``. ``artifacts`` is NOT required — there are no
#: artifacts at SCR time (they are what approval authorizes), so a required
#: artifacts field scored every honest proposal down. Build the mapping from a real
#: SCR with :func:`proposal_from_scr`.
DEFAULT_REQUIRED_FIELDS: tuple[str, ...] = ("title", "outcome", "affected_repos", *SECTION_KEYS)

#: Fields scanned for placeholder text (TBD/TODO/FIXME/???).
CRITICAL_FIELDS: tuple[str, ...] = ("title", "outcome", "affected_repos", *SECTION_KEYS)

#: The ``## Subject:`` line of an SCR body — the proposal's title.
_SUBJECT_RE = re.compile(r"^#{1,3}\s+Subject:\s*(.+?)\s*$", re.MULTILINE)

#: A repo slug (contains a dash): ``otaman-core``, ``otaman-cli``. Used to pull
#: ``affected_repos`` out of the Routing section's prose.
_REPO_SLUG_RE = re.compile(r"\b[a-z][a-z0-9]*(?:-[a-z0-9]+)+\b")


def _subject_from_body(body: str) -> str:
    """The proposal title from the SCR's ``## Subject:`` line (``""`` if absent)."""
    match = _SUBJECT_RE.search(body)
    return match.group(1).strip() if match else ""


def _repos_from_routing(routing_text: str, known_repos: frozenset[str] | None = None) -> list[str]:
    """Repo slugs named in the Routing section (its ruled content names repos).

    The repo LEADS each clause, with prose/parentheticals following
    ("otaman-specs (canon delta); otaman-cli (implementation — cli-agent)"), so take
    the first token of each comma/semicolon-separated clause and keep it only if the
    whole token is a slug. Grabbing every dash-slug instead pulled prose like
    ``cli-agent`` out of a parenthetical and flagged it as a false unknown-repo (cli
    #253: 4 of 10 pending proposals mis-scored, one to 0/100). Order-stable, deduped;
    bounded to the first sentence (repos precede any trailing "who is next" prose).
    """
    if known_repos:
        # IDENTITY, not position (spec-agent ruling 20261227T034815). The
        # positional rule below exists only because a slug SHAPE cannot tell
        # `otaman-cli` from `cli-agent`; a known-repo SET can, so neither the
        # first-token rule nor the first-sentence bound is needed. Both were
        # proxies for identity. Scans the WHOLE section because trailing prose
        # can no longer contribute a false positive — spec-agent's own Routing
        # put its second repo in the SECOND sentence, which the bound discarded.
        # Each declared name is looked for as a whole word, so a one-word name
        # ("app") counts too. A one-word name must also not be a part of a dotted
        # name ("dev.example.org").
        hits: list[tuple[int, str]] = []
        for name in known_repos:
            before, after = (r"[\w-]", r"[\w-]") if "-" in name else (r"[\w.-]", r"[\w-]|\.\w")
            match = re.search(rf"(?<!{before}){re.escape(name)}(?!{after})", routing_text)
            if match:
                hits.append((match.start(), name))
        return [name for _, name in sorted(hits)]
    head = re.split(r"\.\s|\n", routing_text, maxsplit=1)[0]
    out: list[str] = []
    for clause in re.split(r"[,;]", head):
        token = clause.strip().split("(", 1)[0].split()[0] if clause.strip() else ""
        if _REPO_SLUG_RE.fullmatch(token) and token not in out:
            out.append(token)
    return out


def proposal_from_scr(
    scr_body: str,
    openspec: Mapping[str, Any] | None = None,
    *,
    subject: str | None = None,
    known_repos: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Map a real SCR body (+ its ``.openspec.yaml``) to a :func:`lint_proposal` input.

    The ONE core extractor (single-home, spec-agent ruling A): lint meets the corpus
    where it is rather than demanding fields nothing files. ``title`` <- the
    ``## Subject:`` line (or *subject*); ``outcome`` <- ``openspec``'s outcome; the
    seven decision-grade sections <- their bodies (``scr_template.section_bodies``);
    ``affected_repos`` <- the Routing section (:func:`_repos_from_routing`).
    ``artifacts`` is deliberately NOT produced.

    With *known_repos* (the repos ``platform.yaml`` declares), ``affected_repos`` is
    every one of them named anywhere in Routing, and no other name.
    """
    mapping: dict[str, Any] = dict(section_bodies(scr_body))
    mapping["title"] = subject.strip() if subject else _subject_from_body(scr_body)
    # the secret scan reads proposal["body"] — without this the whole SCR was never
    # scanned (cli #253: scan ran on "" for every SCR since it shipped).
    mapping["body"] = scr_body
    if openspec is not None:
        # one reading of the link, shared with the gates (outcome-id 1.1)
        ref = outcome_ref(openspec)
        mapping["outcome"] = ref.outcome_id or ""
        if ref.disagreement:
            mapping["outcome_disagreement"] = ref.disagreement
        if openspec.get("stage"):
            mapping["stage"] = openspec["stage"]
    else:
        mapping["stage"] = "proposed"  # a request with no change file yet
    mapping["affected_repos"] = _repos_from_routing(
        mapping.get("routing", "") or "",
        known_repos=frozenset(known_repos) if known_repos is not None else None,
    )
    return mapping


#: Per-finding score deductions, by level.
_DEDUCTION = {"error": 25, "warn": 10}

#: Placeholder tokens forbidden in critical fields.
_PLACEHOLDER = re.compile(r"\b(TBD|TODO|FIXME|XXX)\b|\?\?\?", re.IGNORECASE)

#: gitleaks-lite: high-confidence secret patterns scanned on the body. Deliberately
#: conservative — the goal is catching a pasted credential, not full DLP.
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("aws-access-key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github-pat", re.compile(r"\bghp_[A-Za-z0-9]{36}\b")),
    ("github-fine-grained-pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("slack-token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("private-key-block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
    (
        "generic-secret-assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret|token|password|passwd)\b\s*[:=]\s*['\"][^'\"\s]{12,}['\"]"
        ),
    ),
)


def score_tier(score: int) -> str:
    """The tier label for a 0-100 ``score`` (D5)."""
    for threshold, label in SCORE_TIERS:
        if score >= threshold:
            return label
    return SCORE_TIERS[-1][1]


@dataclass(frozen=True)
class LintResult:
    """The Stage-1 output: a 0-100 ``score``, its ``tier``, and the ``findings``."""

    score: int
    tier: str
    findings: tuple[LintFinding, ...]


def _field_text(value: Any) -> str:
    """Flatten a field value to searchable text (lists joined)."""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return " ".join(str(v) for v in value)
    return "" if value is None else str(value)


def _is_empty(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (list, tuple, dict)):
        return len(value) == 0
    return False


def scan_secrets(text: str) -> list[str]:
    """Return the codes of secret patterns found in ``text`` (gitleaks-lite).

    Values-free: returns the pattern CODE that matched, never the matched secret.
    """
    hits: list[str] = []
    for code, pattern in _SECRET_PATTERNS:
        if pattern.search(text or ""):
            hits.append(code)
    return hits


#: Fields whose value is DERIVED rather than read, with the derivation named.
#:
#: ``affected_repos`` is computed from the Routing section by
#: :func:`_repos_from_routing` and the mapping value is overwritten
#: unconditionally, so "required field is missing or empty" pointed a reader at a
#: yaml key that nothing consults. spec-agent shipped TWO PRs against that message
#: — adding the field, then correcting its name — and neither could have had any
#: effect, because the derivation runs after the yaml is read (20261227T031740).
#: A refusal must name the cause it actually has.
_DERIVED_FIELD_DETAIL: dict[str, str] = {
    "affected_repos": (
        "no repo slug was found in the Routing section, and this field is DERIVED "
        "from that prose — adding 'affected_repos:' to .openspec.yaml has no effect, "
        "it is overwritten. The extractor bounds to the FIRST SENTENCE, splits on "
        "comma/semicolon, and takes the FIRST TOKEN of each clause, keeping it only "
        "if the whole token is a repo slug. Lead each clause with the slug: "
        "'otaman-cli (launch.sh.j2); otaman-deploy (tenant-init.sh).' A slug inside "
        "a parenthetical is discarded on purpose — matching every dash-slug pulled "
        "prose like 'cli-agent' out of parentheticals and mis-scored 4 of 10 "
        "proposals, one to 0/100 (cli #253)."
    ),
}


def _missing_field_detail(field: str) -> str:
    """The refusal text for an empty required field, naming a derivation if there is one."""
    detail = _DERIVED_FIELD_DETAIL.get(field)
    if detail is not None:
        return f"required field {field!r} is missing or empty: {detail}"
    return f"required field {field!r} is missing or empty"


#: The sections that report what the author observed, so what they cite must exist.
_FACTUAL_SECTIONS = ("problem", "evidence", "impact", "workaround")

#: How many unchecked references the one "not checked" finding names.
_NOT_CHECKED_SHOWN = 8


def _reference_findings(
    proposal: Mapping[str, Any], repos: set[str], program_root: Path | None
) -> list[LintFinding]:
    """Message stems, change ids, requirements and file paths (:mod:`.citations`)."""
    text = _field_text(proposal.get("body")) or "\n\n".join(
        _field_text(proposal.get(f)) for f in CRITICAL_FIELDS
    )
    factual = "\n\n".join(_field_text(proposal.get(f)) for f in _FACTUAL_SECTIONS)
    root = program_root if program_root is not None else _program_of_cwd(repos)
    report = check_citations(text, root, factual=factual)
    findings = [
        LintFinding(
            "unresolved-citation", "error", f"cited {ref!r} does not resolve: {why}", "body"
        )
        for ref, why in report.unresolved
    ]
    if report.not_checked:
        shown = "; ".join(f"{ref} ({why})" for ref, why in report.not_checked[:_NOT_CHECKED_SHOWN])
        more = len(report.not_checked) - _NOT_CHECKED_SHOWN
        findings.append(
            LintFinding(
                "citation-not-checked",
                "info",
                f"not checked: {shown}" + (f"; and {more} more" if more > 0 else ""),
                "body",
            )
        )
    return findings


#: A JTBD id cited anywhere in a proposal; the number is what identifies it.
_JTBD_CITATION = re.compile(r"\bJTBD-(\d+)\b")

#: The number(s) a registry id declares: ``JTBD-57-slug``, or a range ``JTBD-99-102-slug``.
_JTBD_DECLARED = re.compile(r"^JTBD-(\d+)(?:-(\d+)(?=-|$))?")


def _jtbd_numbers(ids: Iterable[str]) -> set[int]:
    matches = (_JTBD_DECLARED.match(str(i).strip()) for i in ids)
    return {int(n) for m in matches if m for n in m.groups() if n}


def _load_platform(root: Path) -> Mapping[str, Any]:
    import yaml

    data = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8"))
    return data if isinstance(data, Mapping) else {}


def _repo_entries(platform: Mapping[str, Any]) -> dict[str, str]:
    """``{name: path}`` for the repos ``platform.yaml`` declares."""
    out: dict[str, str] = {}
    for repo in platform.get("repos") or []:
        entry = repo if isinstance(repo, Mapping) else {"name": repo}
        if entry.get("name"):
            out[str(entry["name"])] = str(entry.get("path") or "")
    return out


def _program_of_cwd(repos: set[str]) -> Path | None:
    """The program around the working directory, if it declares exactly *repos*.

    The match ties the register to the program being linted: a caller linting
    another program's proposal gets no citation check, never the wrong register.
    """
    try:
        root = find_maestro_root()
        if root is None or set(_repo_entries(_load_platform(root))) != repos:
            return None
    except Exception:  # noqa: BLE001 - advisory lint; no program means nothing to check
        return None
    return root


def _declared_jtbd(root: Path) -> set[int] | None:
    """JTBD numbers in the program's outcome register, ``None`` if it declares none.

    Delivered outcomes are kept apart and are still citable. Raises when a register
    is declared and cannot be read.
    """
    files = register_files(root)
    if files is None:
        return None
    records, problems = read_outcomes(files)
    if problems:
        raise ValueError("; ".join(problems))
    return _jtbd_numbers(str(r.get("id", "")) for r in records)


def _citation_findings(
    proposal: Mapping[str, Any],
    repos: set[str],
    known_outcomes: set[str] | None,
    program_root: Path | None,
) -> list[LintFinding]:
    """One finding per cited JTBD id that no registry entry declares."""
    text = " ".join(_field_text(proposal.get(f)) for f in ("body", *CRITICAL_FIELDS))
    cited = sorted({int(n) for n in _JTBD_CITATION.findall(text)})
    if not cited:
        return []
    if known_outcomes is not None:
        declared = _jtbd_numbers(known_outcomes)
        # the outcome field already gets its own unresolved-outcome finding
        own = _jtbd_numbers([_field_text(proposal.get("outcome"))])
        cited = [n for n in cited if n not in own]
    else:
        root = program_root if program_root is not None else _program_of_cwd(repos)
        if root is None:
            return []
        try:
            from_register = _declared_jtbd(root)
        except Exception as exc:  # noqa: BLE001 - say it was not checked, never pass it
            return [
                LintFinding(
                    "citations-unchecked",
                    "info",
                    "cited JTBD ids were not checked: the outcome register could "
                    f"not be read ({type(exc).__name__})",
                    "body",
                )
            ]
        if from_register is None:
            return []
        declared = from_register
    return [
        LintFinding(
            "unresolved-citation",
            "error",
            f"cited id JTBD-{n} resolves to no registry entry",
            "body",
        )
        for n in cited
        if n not in declared
    ]


def lint_proposal(
    proposal: Mapping[str, Any],
    *,
    platform_repos: Iterable[str],
    required_fields: Sequence[str] = DEFAULT_REQUIRED_FIELDS,
    known_outcomes: Iterable[str] | None = None,
    known_change_ids: Iterable[str] | None = None,
    program_root: Path | None = None,
) -> LintResult:
    """Deterministically lint a proposal and emit a 0-100 score + findings (1.1).

    Checks, in order:

    1. **front-matter schema** — every ``required_fields`` key present and
       non-empty (error per missing field);
    2. **resolvable outcome / citations** — ``outcome`` matches the id shape and,
       when ``known_outcomes`` is given, resolves against it; a cited
       ``change_id``, when present and ``known_change_ids`` is given, must
       resolve. Every JTBD id cited in the text must resolve against
       ``known_outcomes`` or, without it, the outcome register of the program at
       ``program_root`` (default: the program around the working directory, used
       only when it declares exactly ``platform_repos``). Message stems, change
       ids, ``Requirement: <name>`` and file paths are looked up there too
       (:func:`otaman_core.citations.check_citations`);
    3. **secret scan** — the ``body`` is scanned by :func:`scan_secrets` (error
       per pattern hit — the CODE only, never the secret);
    4. **no placeholders** — TBD/TODO/FIXME/??? in any :data:`CRITICAL_FIELDS`
       value (error per field);
    5. **affected_repos** — each declared repo resolves against
       ``platform_repos`` (error per unknown repo).

    The score starts at 100 and deducts :data:`_DEDUCTION` per finding, clamped to
    ``[0, 100]``. Never raises and never blocks — the result is advisory (D1).
    """
    findings: list[LintFinding] = []
    repos = set(platform_repos)
    outcomes = set(known_outcomes) if known_outcomes is not None else None
    change_ids = set(known_change_ids) if known_change_ids is not None else None

    # 0. second chance at affected_repos, by IDENTITY rather than position.
    #
    # The extractor derives this from the Routing prose positionally, because the
    # shape of a slug cannot tell `otaman-cli` from `cli-agent`. This function
    # already holds the known-repo set, so it can ask WHAT a token is instead of
    # WHERE it sits — spec-agent's ruling 20261227T034815.
    #
    # Deliberately ADDITIVE and only when the positional pass found nothing: a
    # score can rise or hold and can never fall, and no SCR can LOSE a slug it is
    # credited for today. That makes spec-agent's stated veto condition — "if any
    # SCR loses a slug that IS in platform_repos, stop" — structurally
    # unsatisfiable from this path rather than merely unobserved.
    #
    # It lives here rather than in the extractor because the extractor's callers
    # do not pass the set: cli hands `platform_repos` to this function and not to
    # `proposal_from_scr` (otaman-cli spec_gate_surface.py:153 vs :193), so a
    # fix placed there would need a cli change to take effect, and cli is held by
    # the proposal-pending gate.
    if repos and _is_empty(proposal.get("affected_repos")):
        recovered = _repos_from_routing(
            str(proposal.get("routing", "") or ""), known_repos=frozenset(repos)
        )
        if recovered:
            proposal = {**proposal, "affected_repos": recovered}

    # 1. front-matter schema
    # an outcome is assigned when a change is authored: none is asked for before
    stage = proposal.get("stage")
    early = stage in STAGES and stage_index(str(stage)) < stage_index(OUTCOME_REQUIRED_STAGE)
    for f in required_fields:
        if f == "outcome" and early:
            continue
        if _is_empty(proposal.get(f)):
            findings.append(LintFinding("missing-field", "error", _missing_field_detail(f), f))

    # 2. resolvable outcome + citations
    if disagreement := proposal.get("outcome_disagreement"):
        findings.append(LintFinding("outcome-disagreement", "info", str(disagreement), "outcome"))
    outcome = proposal.get("outcome")
    if isinstance(outcome, str) and outcome.strip():
        if not OUTCOME_ID_RE.fullmatch(outcome.strip()):
            findings.append(
                LintFinding(
                    "malformed-outcome",
                    "warn",
                    f"outcome {outcome!r} is not a resolvable id (expected e.g. JTBD-57)",
                    "outcome",
                )
            )
        elif outcomes is not None and outcome.strip() not in outcomes:
            findings.append(
                LintFinding(
                    "unresolved-outcome",
                    "error",
                    f"outcome {outcome!r} resolves to no registry entry",
                    "outcome",
                )
            )
    change_id = proposal.get("change_id")
    if isinstance(change_id, str) and change_id.strip() and change_ids is not None:
        if change_id.strip() not in change_ids:
            findings.append(
                LintFinding(
                    "unresolved-citation",
                    "error",
                    f"cited change id {change_id!r} does not exist",
                    "change_id",
                )
            )

    findings.extend(_citation_findings(proposal, repos, outcomes, program_root))
    findings.extend(_reference_findings(proposal, repos, program_root))

    # 3. secret scan on body
    for code in scan_secrets(_field_text(proposal.get("body"))):
        findings.append(
            LintFinding("secret-in-body", "error", f"possible secret in body ({code})", "body")
        )

    # 4. no placeholders in critical fields
    for f in CRITICAL_FIELDS:
        if _PLACEHOLDER.search(_field_text(proposal.get(f))):
            findings.append(
                LintFinding("placeholder-in-field", "error", f"placeholder (TBD/TODO) in {f!r}", f)
            )

    # 5. affected_repos resolve against platform.yaml
    affected = proposal.get("affected_repos")
    if isinstance(affected, (list, tuple)):
        for repo in affected:
            if isinstance(repo, str) and repo not in repos:
                findings.append(
                    LintFinding(
                        "unknown-repo",
                        "error",
                        f"affected repo {repo!r} is not declared in platform.yaml",
                        "affected_repos",
                    )
                )

    score = 100 - sum(_DEDUCTION.get(f.level, 0) for f in findings)
    score = max(0, min(100, score))
    return LintResult(score=score, tier=score_tier(score), findings=tuple(findings))


# ---------------------------------------------------------------------------
# 1.4 — per-critic-invocation cost telemetry (D6)


@dataclass(frozen=True)
class CriticCost:
    """One critic-invocation cost record — rides the platform usage plumbing (D6).

    Values-free: identifiers + numbers only (change, critic agent, which pass,
    token counts, USD, ISO timestamp). ``at`` is caller-supplied for determinism.

    ``route`` is the resolved route id this invocation ran on — the canonical
    presentation-free key :attr:`otaman_core.llm_router.Route.id` (pass
    ``effective_route(...).id``), the provenance core owns (llm-router-backend 1.4:
    "telemetry carries the route"). It defaults to ``None``, which means "no router
    configured / the backend default" — a state the gate (2.1 "telemetry distinguishes
    routes") must keep distinguishable from a record that was explicitly routed, so None
    is a real value here, not merely an absent one. Default None keeps every existing
    record and caller valid (no migration).
    """

    change: str
    critic: str
    pass_index: int
    #: ``None`` for a number the harness did not report: unknown, never zero.
    input_tokens: int | None
    output_tokens: int | None
    usd: float | None
    at: str
    route: str | None = None
    model: str | None = None
    #: One of :data:`CRITIC_OUTCOMES`; ``None`` while the session runs.
    outcome: str | None = None
    #: The id of the session the runner started.
    session: str | None = None
    #: ``proposal`` or ``requirement``; a line from before this field is a proposal's.
    kind: str = "proposal"
    level: int | None = None
    #: A requirement session only: the digest of the documents it read.
    text: str | None = None


#: How a started critic session ended.
CRITIC_OUTCOMES: tuple[str, ...] = ("completed", "failed", "timeout", "usage-limit")


def record_critic_cost(
    change: str,
    *,
    critic: str,
    pass_index: int,
    input_tokens: int | None,
    output_tokens: int | None,
    usd: float | None,
    at: str,
    route: str | None = None,
    model: str | None = None,
    outcome: str | None = None,
    session: str | None = None,
    kind: str = "proposal",
    level: int | None = None,
    text: str | None = None,
) -> CriticCost:
    """Build a :class:`CriticCost` for one critic invocation (1.4).

    Validates non-negative counts (or ``None`` for unknown), a sane ``pass_index``
    (1 or 2 — the D2 cap) and a known ``outcome``; raises :class:`ValueError`
    otherwise. :mod:`otaman_core.critic_session` writes the records to disk.

    ``route`` is the resolved route id the invocation ran on (from
    :func:`otaman_core.llm_router.effective_route`), or ``None`` for the backend default
    when no router is configured. Caller-supplied: the value's provenance is core's, but
    the call site knows which agent/invocation this record is for.
    """
    if pass_index < 1 or pass_index > 2:
        raise ValueError(f"pass_index must be 1 or 2 (D2 cap), got {pass_index}")
    for number in (input_tokens, output_tokens, usd):
        if number is not None and not (math.isfinite(number) and number >= 0):
            raise ValueError("token counts and usd must be non-negative, or None if unknown")
    if kind not in ("proposal", "requirement"):
        raise ValueError(f"kind must be proposal or requirement, got {kind!r}")
    if level is not None and level not in (1, 2, 3):
        raise ValueError(f"level must be 1, 2 or 3, got {level!r}")
    if outcome is not None and outcome not in CRITIC_OUTCOMES:
        raise ValueError(f"outcome must be one of {', '.join(CRITIC_OUTCOMES)}, got {outcome!r}")
    return CriticCost(
        change=change,
        critic=critic,
        pass_index=pass_index,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        usd=usd,
        at=at,
        route=route,
        model=model,
        outcome=outcome,
        session=session,
        kind=kind,
        level=level,
        text=text,
    )


def total_critic_cost(records: Iterable[CriticCost]) -> dict[str, Any]:
    """Aggregate critic-cost records: invocation count, tokens, and total USD.

    A total with an unknown part is ``None``: adding only the known parts would
    count the unknown ones as zero.
    """
    recs = list(records)

    def _total(values: list[Any]) -> Any:
        return None if any(v is None for v in values) else sum(values)

    usd = _total([r.usd for r in recs])
    return {
        "invocations": len(recs),
        "input_tokens": _total([r.input_tokens for r in recs]),
        "output_tokens": _total([r.output_tokens for r in recs]),
        "usd": None if usd is None else round(usd, 6),
    }


__all__ = [
    "CRITICAL_FIELDS",
    "CRITIC_OUTCOMES",
    "DEFAULT_REQUIRED_FIELDS",
    "SCORE_TIERS",
    "CriticCost",
    "LintFinding",
    "LintResult",
    "lint_proposal",
    "proposal_from_scr",
    "record_critic_cost",
    "scan_secrets",
    "score_tier",
    "total_critic_cost",
]
