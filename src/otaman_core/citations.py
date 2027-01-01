"""Stage-1 citations: what a proposal refers to, looked up in the program.

spec-proposal-gate: a citation is a reference Stage 1 can look up without the
network — a bus message stem, a change id, a requirement cited as
``Requirement: <name>``, and a repo file path with an optional line. A reference
that cannot be checked is reported as not checked, never as resolved and never as
unresolvable.

An unresolved citation lowers a real score, so each rule here calls something
unresolved only when the place to look is known and was read. Everything else is
"not checked".

A proposal also names what it wants to create. A message stem, a path with a line
and "the change ``x``" can only refer to something that exists. A requirement, a
path without a line and a change folder path count as claims that something exists
only in the text the caller passes as *factual* (what the author observed);
elsewhere a missing one is "not checked". Read-only; no network.
"""

from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

MESSAGE = "message"
CHANGE = "change"
REQUIREMENT = "requirement"
FILE = "file"


@dataclass
class CitationReport:
    """``unresolved`` and ``not_checked`` hold ``(cited reference, reason)`` pairs."""

    unresolved: list[tuple[str, str]] = field(default_factory=list)
    not_checked: list[tuple[str, str]] = field(default_factory=list)


_URL = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s)>\]`'\"]+", re.IGNORECASE)
_PULL_REQUEST = re.compile(r"\bPRs?\s*#?\d+|(?<![\w&])(?:[a-z][a-z0-9-]*\s)?#\d+\b")

# a stem is a compact timestamp, optionally followed by (part of) its slug
_STEM = re.compile(r"(?<![\w-])((?:19|20)\d{6}T\d{6})Z?(-[A-Za-z0-9._-]*)?(?![A-Za-z0-9])")

_ID = r"[a-z0-9]+(?:-[a-z0-9]+)+"
_CHANGE_PATH = re.compile(rf"openspec/changes/(?:archive/\d{{4}}-\d\d-\d\d-)?({_ID})(?![\w<])")
# only the noun ("the change `x`"): "we change `auto-start`" is a verb about a setting
_CHANGE_NAMED = re.compile(
    rf"(?:\b(?:OpenSpec|[Tt]he|[Ii]n|[Ss]ee|[Oo]f)\s+change(?:\s+id)?|\b[Cc]hange\s+id|^Change)"
    rf":?\s+`({_ID})`",
    re.MULTILINE,
)
_TRAIL_LINE = re.compile(rf"^Change:\s+({_ID})\s*$", re.MULTILINE)
# words that say the name is one the proposal wants to create
_PROPOSED = re.compile(r"\b(?:new|create[sd]?|propose[sd]?|add(?:s|ed)?|author)\b", re.IGNORECASE)

_REQUIREMENT = re.compile(r"\bRequirement:[ \t]*")
_REQUIREMENT_HEADING = re.compile(r"^###\s+Requirement:\s*(.+?)\s*$", re.MULTILINE)

_MAY_BE_NEW = "not found, and the proposal may mean to create it"

#: Words a citation must share with a requirement's start before "prose follows the
#: name" is likelier than "no such requirement".
_SAME_START_WORDS = 5

_EXTENSIONS = (
    "py|md|yaml|yml|json|jsonl|toml|sh|ps1|ts|tsx|js|jsx|go|rs|j2|txt|cfg|ini|sql|html|css"
)
_PATH = re.compile(
    rf"(?<![\w.~/<>{{}}*$-])((?:~|\.{{1,2}})?/?(?:[\w.@+-]+/)*[\w.@+-]*\.(?:{_EXTENSIONS}))"
    r"(?::(\d+)(?:-(\d+))?)?(?![\w/<{*-])"
)


def _normal(text: str) -> str:
    return " ".join(re.sub(r"[`*\"'“”]", "", text).split()).casefold()


def _sentence_around(text: str, start: int) -> str:
    """The words before *start* on its line, back to the last sentence end."""
    line = text[text.rfind("\n", 0, start) + 1 : start]
    return re.split(r"[.;]\s", line)[-1]


#: A long-lived caller (the console) lints many proposals in one go.
_LISTING_SECONDS = 30


@lru_cache(maxsize=128)
def _listed_files(folder: Path, _age: int) -> tuple[str, ...] | None:
    """The files of the git repository at *folder*, or ``None`` if it is not one."""
    if not (folder / ".git").exists():
        return None
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=folder,
            capture_output=True,
            timeout=20,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return tuple(listed.stdout.decode("utf-8", "replace").split("\0"))


class _Program:
    """What the program holds, read only when a citation asks for it."""

    def __init__(self, root: Path, factual: str):
        import yaml

        self.root = root
        self.factual = factual
        data = yaml.safe_load((root / "platform.yaml").read_text(encoding="utf-8"))
        self.platform: Mapping[str, Any] = data if isinstance(data, Mapping) else {}

    def claimed(self, ref: str, sentence: str = "") -> bool:
        """Whether the proposal says *ref* exists, not that it should."""
        return ref in self.factual and not _PROPOSED.search(sentence)

    def missing(self, report: CitationReport, ref: str, why: str, sentence: str = "") -> None:
        if self.claimed(ref, sentence):
            report.unresolved.append((ref, why))
        else:
            report.not_checked.append((ref, _MAY_BE_NEW))

    # -- bus -----------------------------------------------------------------

    def message_stems(self) -> list[str]:
        communication = self.platform.get("communication") or {}
        bus = self.root / str(communication.get("bus_path") or ".agents/bus")
        return [path.stem for path in bus.rglob("*.md")]

    # -- specs ---------------------------------------------------------------

    def openspec(self) -> Path | None:
        specs = self.platform.get("specs") or {}
        path = specs.get("path") if isinstance(specs, Mapping) else None
        if not path:
            return None
        found = self.root / str(path) / "openspec"
        return found if found.is_dir() else None

    # -- repo files ----------------------------------------------------------

    def repos(self) -> dict[str, Path]:
        """Declared repos plus the otaman folder, by name."""
        out: dict[str, Path] = {}
        for repo in self.platform.get("repos") or []:
            if isinstance(repo, Mapping) and repo.get("name"):
                out[str(repo["name"])] = self.root / str(repo.get("path") or repo["name"])
        out.setdefault(self.root.name, self.root)
        return out


def _check_messages(text: str, program: _Program, report: CitationReport) -> None:
    cited: dict[str, str] = {}
    for match in _STEM.finditer(text):
        slug = re.sub(r"(\.md)?[._-]*$", "", match.group(2) or "")
        cited.setdefault(match.group(1) + slug, match.group(1))
    if not cited:
        return
    stems = program.message_stems()
    for ref in cited:
        if not stems:
            report.not_checked.append((ref, "the program has no bus messages to look in"))
        elif not any(stem.startswith(ref) for stem in stems):
            report.unresolved.append((ref, "no bus message has this stem"))


def _check_changes(text: str, program: _Program, report: CitationReport) -> None:
    cited: dict[str, bool] = {}  # id -> named as "the change", so it must exist
    for pattern in (_CHANGE_NAMED, _TRAIL_LINE, _CHANGE_PATH):
        for match in pattern.finditer(text):
            if _PROPOSED.search(_sentence_around(text, match.start(1))):
                continue
            cited.setdefault(match.group(1), pattern is not _CHANGE_PATH)
    if not cited:
        return
    openspec = program.openspec()
    changes = openspec / "changes" if openspec else None
    if changes is None or not changes.is_dir():
        report.not_checked.extend((ref, "the specs repo is not checked out") for ref in cited)
        return
    known = {d.name for d in changes.iterdir() if d.is_dir()}
    if (changes / "archive").is_dir():
        # archived as <date>-<id>, with "-superseded" when another change replaced it
        known |= {
            re.sub(r"^\d{4}-\d\d-\d\d-|-superseded$", "", d.name)
            for d in (changes / "archive").iterdir()
            if d.is_dir()
        }
    for ref, named in cited.items():
        if ref in known:
            continue
        if named:
            report.unresolved.append((ref, "no such change"))
        else:
            program.missing(report, ref, "no such change")


def _shared_words(a: str, b: str) -> int:
    count = 0
    for left, right in zip(a.split(), b.split(), strict=False):
        if left.rstrip(".,:") != right.rstrip(".,:"):
            break
        count += 1
    return count


def _check_requirements(text: str, program: _Program, report: CitationReport) -> None:
    cited: dict[str, tuple[str, str]] = {}  # shown -> (text after the colon, sentence)
    for match in _REQUIREMENT.finditer(text):
        before = _sentence_around(text, match.start())
        if before.lstrip().startswith("#"):
            continue  # a heading writes a requirement, it does not cite one
        rest = text[match.end() :].split("\n\n", 1)[0]
        shown = re.split(r"[.;)\n]\s|[;)\n]|\.$", rest, maxsplit=1)[0].strip()
        if shown:
            cited.setdefault(shown, (rest, before))
    if not cited:
        return
    openspec = program.openspec()
    if openspec is None:
        report.not_checked.extend(
            (f"Requirement: {shown}", "the specs repo is not checked out") for shown in cited
        )
        return
    names: set[str] = set()
    for spec in openspec.rglob("spec.md"):
        names.update(
            _normal(n) for n in _REQUIREMENT_HEADING.findall(spec.read_text("utf-8", "replace"))
        )
    for shown, (rest, before) in cited.items():
        after, phrase = _normal(rest), _normal(shown).rstrip(".,:")
        whole = any(re.match(rf"{re.escape(name)}(?!\w)", after) for name in names)
        # a citation may give only the start of a long name
        start = any(name.startswith(phrase) for name in names)
        if whole or (start and len(phrase.split()) >= 3):
            continue
        ref = f"Requirement: {shown}"
        if start or any(_shared_words(after, name) >= _SAME_START_WORDS for name in names):
            report.not_checked.append((ref, "cannot tell where the requirement's name ends"))
        elif program.claimed(shown, before):
            report.unresolved.append((ref, "no spec has this requirement"))
        else:
            report.not_checked.append((ref, _MAY_BE_NEW))


def _long_enough(path: Path, line: int) -> bool:
    return line <= len(path.read_bytes().splitlines())


def _check_files(text: str, program: _Program, report: CitationReport) -> None:
    seen: set[str] = set()
    for match in _PATH.finditer(text):
        path, first, last = match.group(1), match.group(2), match.group(3)
        ref = path + (f":{first}" + (f"-{last}" if last else "") if first else "")
        if ref in seen or _STEM.search(path) or "openspec/changes/" in path:
            continue  # message stems and change folders have their own check
        if re.fullmatch(rf"(?:.*/)?\.(?:{_EXTENSIONS})", path):
            continue  # "a .yaml file" names a kind of file, not a file
        seen.add(ref)
        if path.startswith(("/", "~")):
            report.not_checked.append((ref, "a path outside the program's repos"))
            continue
        relative = re.sub(r"^(\.{1,2}/)+", "", path)
        line = int(last or first or 0)
        repos = program.repos()
        head, _, tail = relative.partition("/")
        if tail and head in repos:
            target = repos[head] / tail
            if not repos[head].is_dir():
                report.not_checked.append((ref, f"{head} is not checked out"))
            elif not target.is_file():
                if line:
                    report.unresolved.append((ref, f"no such file in {head}"))
                else:
                    sentence = _sentence_around(text, match.start())
                    program.missing(report, ref, f"no such file in {head}", sentence)
            elif line and not _long_enough(target, line):
                report.unresolved.append((ref, f"the file has fewer than {line} lines"))
            continue
        # no repo named: look for the path, whole or as a tail, in every repo
        found: list[Path] = []
        unread = False
        for folder in repos.values():
            files = _listed_files(folder, int(time.monotonic() // _LISTING_SECONDS))
            if files is None:
                unread = True
                continue
            found.extend(folder / f for f in files if f == relative or f.endswith(f"/{relative}"))
        found = [f for f in found if f.is_file()]
        if found:
            if line and not any(_long_enough(f, line) for f in found):
                report.unresolved.append((ref, f"no such file has {line} lines"))
        elif line and not unread:
            report.unresolved.append((ref, "no repo has this file"))
        else:
            report.not_checked.append((ref, "no repo named, and no repo has it"))


def check_citations(text: str, root: Path | None, *, factual: str = "") -> CitationReport:
    """Look up every citation in *text* in the program at *root*.

    *factual* is the part of *text* that says what exists (see the module notes).
    With no program (``None``) every citation is reported as not checked.
    """
    report = CitationReport()
    for url in dict.fromkeys(_URL.findall(text)):
        report.not_checked.append((url.rstrip(".,"), "a URL"))
    text = _URL.sub(" ", text)
    for ref in dict.fromkeys(m.strip() for m in _PULL_REQUEST.findall(text)):
        report.not_checked.append((ref, "a pull request number"))
    checks = (_check_messages, _check_changes, _check_requirements, _check_files)
    program = None
    if root is not None:
        try:
            program = _Program(root, factual)
        except Exception:  # noqa: BLE001 - unreadable program: nothing can be looked up
            program = None
    if program is None:
        cites = _STEM.search(text) or _CHANGE_PATH.search(text) or _CHANGE_NAMED.search(text)
        if cites or _TRAIL_LINE.search(text) or _REQUIREMENT.search(text) or _PATH.search(text):
            report.not_checked.append(("citations", "no program was found to look in"))
        return report
    for check in checks:
        try:
            check(text, program, report)
        except Exception as exc:  # noqa: BLE001 - say it was not checked, never pass it
            kind = check.__name__.removeprefix("_check_")
            report.not_checked.append((kind, f"could not be read ({type(exc).__name__})"))
    return report


__all__ = ["CitationReport", "check_citations"]
