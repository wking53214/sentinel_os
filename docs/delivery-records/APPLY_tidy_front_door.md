# Delivery record: tidy the repo front door

Branch: fix/tidy-front-door (from `main` at `64aeab7`)

## Why

The 2026-12-13 re-run of the scorecard named one cheap, visible problem for anyone opening the repository for the first time: 36
internal delivery notes sat at the repo root next to the README, LICENSE and SECURITY, so the front page read like a workshop
floor. No code or behaviour is involved.

## Steps

1. Step 1 (`acaa41b`): all 36 `APPLY_*.md` notes moved with `git mv` to `docs/delivery-records/`. Pure renames: 36 files, 0 lines
   changed, every one reported as a rename at 100% similarity.
2. Step 2 (`6310229`): the three reader-facing pointers to the old location now give the new one: `README.md` (the AI-assistance
   section), `docs/README.md` (the index row) and `sentinel_os/DEPLOYMENT.md` (the verdict receipts line).
3. Step 3 (`6dc1711`): `CLAUDE.md` rule 6 gains one clause saying where delivery records are kept. No rule is changed or relaxed.
   This is its own commit so the owner can drop it and keep the move. If dropped, the next agent run will put its note back at
   the repo root.
4. Step 4: this record, `docs/delivery-records/README.md` (an index built from each note's own title), and a changelog entry.

## What was left as written, on purpose

- `COMPLIANCE.md`, `docs/CHANGELOG.md` entries before today, and the notes themselves name notes by bare file name. Those names
  still identify the note and all of them are in the new folder, so rewriting dated prose would have been churn. The folder README
  says so.
- Two test files mention a note name inside a docstring (`Tests/test_cohort_governance_split.py`, `Tests/test_obligation_coverage.py`).
  Tests were not touched.
- `docs/pass3/` and `docs/architecture/` are labelled historical snapshots; their mentions were not edited.
- `OUTSIDE_REVIEW_v0_partial_run_v1.md` stays at the root. Its own text says not to edit it and the owner asked for it there.

## Checked

- Nothing in code, tools, tests or CI reads the root notes (searched every file for the note names; only prose and two docstrings).
- Every relative link in `README.md`, `docs/README.md` and `docs/delivery-records/README.md` resolves.
- Doc tests and `tools` tests pass after each step; full suite, ruff, bandit and `doc_freshness` are recorded in the pull request.

## Pre-existing tests edited

None.
