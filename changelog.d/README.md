# changelog.d — per-PR changelog fragments

One file per PR, written by a human, **customer-facing**. At release-cut time
`otaman-deploy`'s assembler collects the accumulated fragments from every
bundled repo (this one included) and renders the release notes from them —
nothing else (not commit messages, not PR bodies, not source strings) reaches
the notes. See `release-notes-sibling-coverage`.

**Filename:** `<pr>.<category>.md` (e.g. `71.feature.md`)

> Use the number of the PR this fragment ships in, **not** the next number you
> expect to get. An open PR can already hold it — dependabot's sat on `148` while
> `#149` was being written, so `148.feature.md` described `#149`'s work and
> pointed the release notes at an unrelated, unmerged dependency bump. A squash
> that lands another branch's commits can move it too: `157.feature.md` named a
> PR that was closed after its content shipped in `#158`. Both were corrected by
> rename; if the number is already taken or the PR is still open when you write
> the fragment, check before you commit it — `gh pr view <n>` costs a second and
> the wrong number is a wrong link in a customer-facing release note.
**Categories:** `feature` · `fix` · `doc` · `removal` · `misc`

Write the line for someone running Otaman, not for the reviewer:

    Blocked-entry lists now read identically over the CLI and MCP.

To skip a PR that ships nothing customer-facing, put `changelog: exempt` in the
PR body. CI blocks a shipped-code PR that has neither a fragment nor the marker.

The convention (directory, filename, categories, exemption marker) lives in this
repo's git policy (`GIT_STANDARD_RULES["changelog_fragment"]`) and is evaluated
by `otaman_core.changelog_fragment` — the same module the CI gate runs
(`python -m otaman_core.changelog_fragment --check`). This file just explains
the convention, and is itself never a fragment.

**Clearing:** fragments are cleared by THIS repo's owner after the cut that
consumes them (on the `fragments-consumed` signal), by exact filename from the
release manifest — this README always survives.
