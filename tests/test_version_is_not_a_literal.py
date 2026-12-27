"""`__version__` is READ from the installed distribution, never written twice.

A hardcoded `__version__` skewed from the dist metadata in the shipped bundle:
cli-agent measured `importlib.metadata.version('otaman-core') -> 0.5.26` and
`otaman_core.__version__ -> 0.3.0` in the SAME interpreter, same install, same
moment (20261227T013151). The deploy cut sets the distribution version at build
time and cannot rewrite a module literal, so the two could only ever agree by
accident.

The VALUE test alone is vacuous here: under `uv run` the dist version and the
old literal are both `0.3.0`, so reverting the fix would still pass it. The
structural test is the one that bites — it reads the source and refuses a
string literal assignment, which is the only shape that can skew.
"""

from __future__ import annotations

import ast
from pathlib import Path

import otaman_core

_INIT = Path(otaman_core.__file__)


def test_version_matches_the_installed_distribution() -> None:
    from importlib.metadata import PackageNotFoundError
    from importlib.metadata import version as installed_version

    try:
        dist = installed_version("otaman-core")
    except PackageNotFoundError:
        assert otaman_core.__version__ == "0.0.0+not-installed", (
            "with no installed distribution there is no honest version to report"
        )
        return
    assert otaman_core.__version__ == dist, (
        f"__version__ {otaman_core.__version__!r} != dist metadata {dist!r} — "
        "the skew cli-agent measured in the shipped bundle"
    )


def test_version_is_never_assigned_a_string_literal() -> None:
    """The non-vacuous half: a literal is the only shape that can skew.

    Under `uv run` the dist version and the retired literal are the same string,
    so a value assertion cannot see the regression. This reads the AST instead.
    """
    tree = ast.parse(_INIT.read_text(encoding="utf-8"))
    offenders: list[int] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if "__version__" not in names:
            continue
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            if node.value.value != "0.0.0+not-installed":  # the honest sentinel
                offenders.append(node.lineno)
    assert offenders == [], (
        f"__version__ is assigned a string literal at {_INIT.name}:{offenders} — "
        "it must be read from importlib.metadata so the cut cannot skew it"
    )
