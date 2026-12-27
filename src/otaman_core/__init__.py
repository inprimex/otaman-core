"""Otaman platform kernel package.

Home for shared types, schemas, and primitives with two or more consumers
across the otaman-* repositories (the two-consumer rule from ADR-001). Code
that only one repository needs stays in that repository.
"""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _installed_version

#: The version of the INSTALLED distribution, read from its metadata.
#:
#: Never a literal.  A hardcoded ``__version__`` skewed from the dist metadata in
#: the shipped bundle: cli-agent measured ``importlib.metadata.version
#: ('otaman-core') -> 0.5.26`` and ``otaman_core.__version__ -> 0.3.0`` in the
#: SAME interpreter, same install, same moment (20261227T013151).  The deploy cut
#: sets the distribution version at build time and cannot rewrite a module
#: literal, so the two could only ever agree by accident — and the skew lied in
#: the "looks older than it is" direction, which is the direction that makes a
#: consumer think it is missing a symbol it actually has.
#:
#: Reading the metadata makes them the same value by construction. In a source
#: tree with no installed distribution there is no honest version to report, so
#: it says so rather than naming one.
try:
    __version__ = _installed_version("otaman-core")
except PackageNotFoundError:  # a source checkout with no install — say so
    __version__ = "0.0.0+not-installed"
