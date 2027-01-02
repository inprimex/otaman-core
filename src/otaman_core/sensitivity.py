"""The sensitivity class of a proposal.

proposal-sensitivity-class 1.1. A spec-change-request may carry
``sensitivity: <class>``; no field means unrestricted. The classes are the ones the
program's ``verification-gates.yaml`` names. A request that revises another keeps
its class, and only ``human`` may change or drop it.

:func:`sensitivity_to_file` is for whoever files a request,
:func:`proposal_sensitivity` for whoever dispatches or shows one. Both raise
``ValueError`` when the answer is not certain: then file nothing, or send the
proposal to no critic.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from otaman_core.proposal_chain import request_chain, revision_chain
from otaman_core.verification_gates import parse_verification_gates

SENSITIVITY_FIELD = "sensitivity"
_GATES_FILE = "verification-gates.yaml"
_HUMAN = "human"


class SensitivityError(ValueError):
    """The class is not declared, may not be changed, or cannot be told."""


def declared_sensitivity_classes(root: Path) -> frozenset[str]:
    """The classes the program names, in ``clearances`` or ``sensitivity-overrides``.

    *root* is the otaman folder. No file: none. Raises :class:`SensitivityError`
    when the file exists and cannot be read or parsed.
    """
    import yaml

    try:
        text = (Path(root) / _GATES_FILE).read_text(encoding="utf-8")
        config = parse_verification_gates(yaml.safe_load(text))
    except FileNotFoundError:
        return frozenset()
    except Exception as exc:  # noqa: BLE001 - whatever fails, the classes are unknown
        raise SensitivityError(f"{_GATES_FILE} cannot be read or parsed: {exc}") from exc
    classes = {c for granted in config.clearances.values() for c in granted}
    for hook in config.hooks.values():
        classes.update(map(str, hook.sensitivity_overrides))
    return frozenset(classes)


def validate_sensitivity(root: Path, value: object) -> str:
    """*value* if the program declares it; otherwise refused, naming the classes."""
    declared = declared_sensitivity_classes(root)
    if not (isinstance(value, str) and value in declared):
        allowed = ", ".join(sorted(declared)) or "none"
        raise SensitivityError(f"unknown sensitivity class {value!r}; declared classes: {allowed}")
    return value


def _written(front: dict[str, Any], stem: str) -> str | None:
    if SENSITIVITY_FIELD not in front:
        return None
    value = front[SENSITIVITY_FIELD]
    if not (isinstance(value, str) and value.strip()):
        raise SensitivityError(f"{stem} carries an unreadable sensitivity: {value!r}")
    return value.strip()


def proposal_sensitivity(root: Path, stem: str) -> str | None:
    """The class a filed request carries, inherited included; ``None`` is unrestricted.

    The value is returned as written even when the program does not declare it:
    :func:`~otaman_core.verification_gates.select_critics` gives such a class to no
    critic. Inheritance follows ``revises``: a revision by anyone but ``human``
    cannot drop or swap the class, whatever its text says.
    """
    chain = revision_chain(root, stem)
    first_stem, front = chain[-1]
    effective = _written(front, first_stem)
    for revision, front in reversed(chain[:-1]):
        value = _written(front, revision)
        if str(front.get("from")).strip() == _HUMAN or effective is None:
            effective = value
    return effective


def sensitivity_to_file(
    root: Path,
    requested: str | None = None,
    *,
    sender: str,
    revises: str | None = None,
    drop: bool = False,
) -> str | None:
    """The ``sensitivity`` value to write on a request about to be filed.

    ``None`` means write no field. *requested* is what the filer asked for;
    *revises* the stem of the request being revised, whose class is inherited when
    nothing is asked. *drop* removes an inherited class and is ``human``'s alone.
    """
    human = sender == _HUMAN
    inherited = None
    if revises is not None:
        if not human:
            request_chain(root, revises, proposer=sender)  # only one's own request
        inherited = proposal_sensitivity(root, revises)
    if drop:
        if requested is not None:
            raise SensitivityError("ask for a class or drop it, not both")
        if inherited is not None and not human:
            raise SensitivityError(f"only human may drop the class {inherited!r}")
        return None
    if requested is None:
        return None if inherited is None else validate_sensitivity(root, inherited)
    if inherited is not None and requested != inherited and not human:
        raise SensitivityError(
            f"a revision carries the class of the request it revises, {inherited!r}; "
            f"only human may change it to {requested!r}"
        )
    return validate_sensitivity(root, requested)


__all__ = [
    "SENSITIVITY_FIELD",
    "SensitivityError",
    "declared_sensitivity_classes",
    "proposal_sensitivity",
    "sensitivity_to_file",
    "validate_sensitivity",
]
