"""The ``test-environment:`` block — ports a program owns, packages its tests need.

test-environment-provisioning tasks 1.1, 1.2, and the core half of seam 4.1.

A program MAY declare the TCP ports its tests bind and the host packages they
require. **The declaration is the only input to opening a port**: nothing opens a
port that is not declared, so an iteration needing an undeclared one states the
gap and stops rather than prompting for a privileged action.

This module is the single home (two-consumer rule) for what that block means,
consumed by core's schema mirror and deploy's provisioning pass. Seam 4.1 is
specific about the shape of that dependency: deploy asserts against CORE's
definition, **never a local copy of the field names** — so the key and the field
names are exported as constants rather than left as strings for each side to
spell. A provisioning pass that hardcodes ``"ports"`` is one rename away from
silently provisioning nothing.

Absent block, absent fields, and empty lists are all legal and mean "declares
nothing" — a program without this block validates exactly as it did before
(task 1.1's additive requirement). What is NOT legal is a malformed declaration:
a port outside 1-65535, a reversed range, or a non-string package. Those are
refused loudly, because the failure they would otherwise produce arrives later,
inside a provisioning pass running with elevated rights.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

#: The top-level key in ``platform.yaml``. Exported so deploy's provisioning pass
#: reads the block by core's name for it (seam 4.1).
TEST_ENVIRONMENT_KEY = "test-environment"

#: The field names inside the block. Exported for the same reason as the key: a
#: consumer spelling ``"ports"`` locally diverges silently on a rename, and the
#: symptom is a pass that provisions nothing while reporting success.
PORTS_FIELD = "ports"
PACKAGES_FIELD = "packages"

#: Every field the block may carry. A key outside this set is refused, so a
#: misspelled field is not silently ignored — the misspelling class that made
#: ``local-only`` vs ``local_only_classes`` an unguarded tenant (llm_router).
FIELDS: tuple[str, ...] = (PORTS_FIELD, PACKAGES_FIELD)

#: Valid TCP port bounds. 0 is excluded: it means "any free port" to the kernel,
#: which is the opposite of a declaration.
MIN_PORT = 1
MAX_PORT = 65535

#: ``8090-8099`` — an inclusive range, the form the requirement's own scenario uses.
_RANGE = re.compile(r"^\s*(\d{1,5})\s*-\s*(\d{1,5})\s*$")


class TestEnvironmentError(ValueError):
    """A ``test-environment:`` block that the declaration shape does not permit."""

    #: Not a pytest suite. Both public names here begin with "Test" because the
    #: BLOCK is called ``test-environment``, and pytest would otherwise try to
    #: collect them and emit a warning that masks real ones.
    __test__ = False


@dataclass(frozen=True)
class TestEnvironment:
    """What a program declares its tests need.

    ``ports`` is EXPANDED and sorted: a range declaration becomes the individual
    ports it covers, so a consumer iterates concrete values and cannot
    accidentally treat ``"8090-8099"`` as one port. ``declares_nothing`` is the
    honest state for an absent block, and exists so a pass can SAY it rather than
    reporting a successful port step over an empty list.
    """

    #: Not a pytest suite — see :class:`TestEnvironmentError`.
    __test__ = False

    ports: tuple[int, ...] = ()
    packages: tuple[str, ...] = ()

    @property
    def declares_nothing(self) -> bool:
        return not self.ports and not self.packages

    def declares_port(self, port: int) -> bool:
        """Whether *port* is declared — the only permission to open one."""
        return port in self.ports


def parse_test_environment(config: Mapping[str, Any]) -> TestEnvironment:
    """Parse the top-level ``test-environment:`` block (absent -> declares nothing).

    Additive by construction: a config without the block yields an empty
    :class:`TestEnvironment` and no error, so every platform.yaml valid before this
    change is still valid (task 1.1).
    """
    raw = config.get(TEST_ENVIRONMENT_KEY)
    if raw is None:
        return TestEnvironment()
    if not isinstance(raw, Mapping):
        raise TestEnvironmentError(f"{TEST_ENVIRONMENT_KEY!r} must be a mapping")

    stray = set(raw) - set(FIELDS)
    if stray:
        raise TestEnvironmentError(
            f"{TEST_ENVIRONMENT_KEY}: unknown field(s) {sorted(stray)!r}; "
            f"known fields are {list(FIELDS)}"
        )

    return TestEnvironment(
        ports=_parse_ports(raw.get(PORTS_FIELD)),
        packages=_parse_packages(raw.get(PACKAGES_FIELD)),
    )


def _parse_ports(value: Any) -> tuple[int, ...]:
    """Expand a ports declaration into sorted, de-duplicated concrete ports."""
    if value is None:
        return ()
    if not isinstance(value, list):
        raise TestEnvironmentError(
            f"{TEST_ENVIRONMENT_KEY}.{PORTS_FIELD} must be a list of ports or ranges"
        )
    out: set[int] = set()
    for item in value:
        out.update(_expand_port_item(item))
    return tuple(sorted(out))


def _expand_port_item(item: Any) -> set[int]:
    where = f"{TEST_ENVIRONMENT_KEY}.{PORTS_FIELD}"
    if isinstance(item, bool):
        # bool is an int subclass; True would otherwise become port 1.
        raise TestEnvironmentError(f"{where}: {item!r} is not a port")
    if isinstance(item, int):
        return {_checked_port(item, where)}
    if isinstance(item, str):
        m = _RANGE.match(item)
        if m:
            low = _checked_port(int(m.group(1)), where)
            high = _checked_port(int(m.group(2)), where)
            if low > high:
                raise TestEnvironmentError(
                    f"{where}: range {item!r} runs backwards ({low} > {high})"
                )
            return set(range(low, high + 1))
        if item.strip().isdigit():
            return {_checked_port(int(item.strip()), where)}
        raise TestEnvironmentError(
            f"{where}: {item!r} is neither a port nor an inclusive range like '8090-8099'"
        )
    raise TestEnvironmentError(f"{where}: {item!r} is not a port or range")


def _checked_port(port: int, where: str) -> int:
    if not (MIN_PORT <= port <= MAX_PORT):
        raise TestEnvironmentError(f"{where}: port {port} is outside {MIN_PORT}-{MAX_PORT}")
    return port


def _parse_packages(value: Any) -> tuple[str, ...]:
    """Host package names, de-duplicated, order preserved as declared."""
    if value is None:
        return ()
    if not isinstance(value, list):
        raise TestEnvironmentError(
            f"{TEST_ENVIRONMENT_KEY}.{PACKAGES_FIELD} must be a list of package names"
        )
    seen: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise TestEnvironmentError(
                f"{TEST_ENVIRONMENT_KEY}.{PACKAGES_FIELD}: {item!r} is not a package name"
            )
        name = item.strip()
        if name not in seen:
            seen.append(name)
    return tuple(seen)
