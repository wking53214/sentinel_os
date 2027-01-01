# One file per COMPLIANCE.md revision

The owner asked for this on January 1, 2027, after every open pull request conflicted on the "Last Updated" line of
`COMPLIANCE.md`. Each one added its entry at the front of that one line, which had grown to 71,000 characters.

| Step | What changed |
|---|---|
| 1 | `tools/doc_freshness.py` reads revision entries from `docs/compliance-revisions/`, as part of the document. |
| 2 | The old line moved there word for word, as one file. The body of `COMPLIANCE.md` is unchanged. |
| 3 | The folder's first new entry, `CONTRIBUTING.md`, the CI comment, the docs index, the changelog and this record. |

## What the gate holds now

- **The same files are watched.** 69 source files before and after. 32 of them are named only in the old line, so a gate
  that read `COMPLIANCE.md` alone would have dropped them.
- **Every entry needs a real stamp**, not only the newest. The 28-day limit still applies to the newest.
- **Each change needs its own refresh.** Before, a file was compared with the last edit of the document. With separate
  files, two correct branches would have failed that after both merged. Now a change is covered only by an entry in the
  same commit or one built on it, so an entry on one branch does not cover another branch's unrecorded change.
- **A merge is never a refresh.** A watched file whose merge was edited by hand needs an entry in a later commit.

## One thing is looser

Two branches that change the same watched file, each with its own entry, now merge with no new entry when git combines
them by itself. Before, the conflict on the line forced a stop there, though it asked for no re-check of the claims.

## Not changed

Two pull requests that both add to the top of `docs/CHANGELOG.md` can still conflict.

## Pre-existing tests edited (rule 6)

None. Eight test functions added to `tools/test_doc_freshness.py`. The gate still accepts a stamp on the document's own line.
