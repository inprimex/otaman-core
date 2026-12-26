"""Which flag-shaped tokens does an argparse parser NOT know?

The single home for the rule, hosted here because **two packages need it and
neither may import the other**: otaman-cli depends on otaman-bridge (measured —
cli declares otaman-bridge, bridge declares only otaman-core and imports no cli),
so bridge consuming ``otaman_cli.argparse_flags`` would invert that. Both depend
on core. Same argument that moved ``subject_refusal`` here in cli #361.

Ported at cli-agent's request (20261226T010038) from ``otaman_cli.argparse_flags``
(cli #374), logic unchanged so their identity guard holds when they delete their
copy and consume this.

**The problem it solves.** argparse reports an unrecognised option only when the
parse gets that far. With a REQUIRED subparser it does not: given
``otaman accounts --zzz-not-a-flag``, the "following arguments are required:
subcommand" error fires FIRST and the flag is never named. Measured by cli-agent
2026-12-26 across ``accounts``, ``models``, ``mcp-config``, ``onboard`` and
``routing`` — each exited non-zero and wrote nothing, so never a safety hole,
while leaving the operator to spot their own typo.

**The known set is DERIVED from the parser, never listed.** A hand-written set
beside an argparse definition is two descriptions of one thing, and the one that
is not executed goes stale — which is how ``launcher resolve --otaman-root`` came
to be refused by its own guard in cli #372. Walking ``action.choices`` reaches
subparser options too, so ``accounts add --config-dir`` stays legal.

**Known coupling:** :func:`known_options` reads ``parser._actions``, a private
argparse attribute, because argparse exposes no public accessor for a parser's
actions. Stated rather than hidden: this is the kernel depending on a stdlib
internal, and a test asserts the subparser reach so a change in that internal
fails loudly rather than silently narrowing the known set.

A leaf: imports ``argparse`` and ``re`` and nothing from this package, so any
script can use it without pulling anything in behind it.
"""

from __future__ import annotations

import argparse
import re

__all__ = ["known_options", "unknown_argparse_flags"]

#: A negative number is not a mistyped flag. Mirrors the rule in otaman-cli's
#: ``commands.unknown_flags``; kept inline so this leaf imports nothing.
_NEGATIVE_NUMBER_RE = re.compile(r"-\d+(?:\.\d+)?")


def known_options(parser: argparse.ArgumentParser) -> frozenset[str]:
    """Every option string *parser* or any of its subparsers accepts.

    Subparsers are reached through each action's ``choices`` mapping, which
    argparse populates with the child parsers themselves.
    """
    found: set[str] = set()
    stack: list[argparse.ArgumentParser] = [parser]
    seen: set[int] = set()
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        for action in current._actions:
            found.update(action.option_strings)
            choices = getattr(action, "choices", None)
            if isinstance(choices, dict):
                stack.extend(
                    child
                    for child in choices.values()
                    if isinstance(child, argparse.ArgumentParser)
                )
    return frozenset(found)


def unknown_argparse_flags(parser: argparse.ArgumentParser, argv: list[str]) -> list[str]:
    """Flag-shaped tokens in *argv* that *parser* does not accept, in order, deduped.

    Returns rather than prints, so the caller names its own verb.
    """
    allowed = known_options(parser)
    out: list[str] = []
    for token in argv:
        if not token.startswith("-") or token == "-" or token in allowed or token in out:
            continue
        if _NEGATIVE_NUMBER_RE.fullmatch(token):
            continue
        out.append(token)
    return out
