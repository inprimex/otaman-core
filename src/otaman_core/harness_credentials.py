"""The ``harness_credentials:`` block — which credentials a program's agents need.

``harness-credential-cascade`` tasks 2.1 (the declaration's home and shape) and
2.2 (it is read through the existing program-context accessors, never by
re-parsing ``platform.yaml``).

A program MAY declare the credential variable names its harness processes
require. **The declaration is the only input to exporting a credential**: the
launcher exports what is declared and nothing else, so a key added to a secrets
file for one purpose does not silently reach every agent process on the host
(design D3).

Shape, beside ``test-environment:``::

    harness_credentials:
      - ANTHROPIC_API_KEY

This module is the single home for what that block MEANS, mirroring
:mod:`otaman_core.test_environment` deliberately rather than inventing a second
shape for the same job — same absent/empty/malformed contract, same
``Mapping``-in signature, same exported field names.

THE KEY LIVES IN :mod:`otaman_core.spawn`, not here. ``OTAMAN_HARNESS_CREDENTIALS_KEY``
was published there for seam 5.1 and three repos already import it from there
(cli 3.x, deploy 4.x, runner 4b.x); re-homing it would break them for tidiness.
So this module imports the key rather than restating it — restating would be the
exact literal 5.1 forbids.

2.2's constraint, and why the signature is what it is: this takes an ALREADY
PARSED mapping. Nothing here opens ``platform.yaml``. Callers reach the config
through the existing accessor (:func:`otaman_core.owner_paths.load_platform_config`)
and pass the mapping in — the same constraint
``test-environment-provisioning`` 1.2 placed on its own block, for the same
reason: a second parser of the same file is a second answer to "what does this
program declare".

Absent block, absent field and an empty list are all legal and mean "declares
nothing" — a program without this block behaves exactly as before. What is NOT
legal is a malformed declaration: a non-list, a non-string entry, or a name that
is not a valid environment variable. Those are refused loudly, because the
failure they would otherwise produce arrives later, inside a launcher that has
already decided to spawn.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from otaman_core.spawn import OTAMAN_HARNESS_CREDENTIALS_KEY

#: A POSIX environment variable name. An entry failing this cannot be exported by
#: the launcher at all, so it is refused at declaration time rather than becoming
#: a shell error inside a spawn.
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class HarnessCredentialsError(ValueError):
    """A ``harness_credentials:`` block the declaration shape does not permit."""


@dataclass(frozen=True)
class HarnessCredentials:
    """What a program declares its harness processes need.

    ``names`` are variable names only — never values. Nothing in core resolves
    them; resolution happens at the call site through the credential cascade
    (:func:`otaman_core._secrets.resolve_cascade`), and a resolved value is
    never stored here or logged.
    """

    names: tuple[str, ...] = ()

    @property
    def declares_nothing(self) -> bool:
        return not self.names

    def declares(self, name: str) -> bool:
        return name in self.names


def parse_harness_credentials(config: Mapping[str, Any]) -> HarnessCredentials:
    """Parse the top-level ``harness_credentials:`` block (absent -> declares nothing).

    *config* is an ALREADY PARSED ``platform.yaml`` mapping — 2.2 forbids this
    module opening the file itself.
    """
    raw = config.get(OTAMAN_HARNESS_CREDENTIALS_KEY)
    if raw is None:
        return HarnessCredentials()
    if isinstance(raw, str) or not isinstance(raw, (list, tuple)):
        raise HarnessCredentialsError(
            f"{OTAMAN_HARNESS_CREDENTIALS_KEY!r} must be a list of variable names, "
            f"got {type(raw).__name__}"
        )
    names: list[str] = []
    for entry in raw:
        if not isinstance(entry, str):
            raise HarnessCredentialsError(
                f"{OTAMAN_HARNESS_CREDENTIALS_KEY!r} entries must be strings, "
                f"got {type(entry).__name__}"
            )
        name = entry.strip()
        if not _ENV_NAME_RE.match(name):
            raise HarnessCredentialsError(
                f"{name!r} is not a valid environment variable name, so the launcher "
                f"could not export it — declared under {OTAMAN_HARNESS_CREDENTIALS_KEY!r}"
            )
        if name not in names:
            names.append(name)
    return HarnessCredentials(names=tuple(names))


__all__ = [
    "HarnessCredentials",
    "HarnessCredentialsError",
    "parse_harness_credentials",
]
