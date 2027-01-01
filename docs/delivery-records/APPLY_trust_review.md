# Delivery record: trust review

On `main` @ `52310f7`, merged with `f7d4b6e`. Code ends at `f24c9e9`. Date: January 1, 2027.

Five attack passes on `main`, corrections, then three validation passes. What was found, proved and left is in
[`docs/assurance/`](../assurance/PRODUCTION_READINESS.md). This record is for whoever upgrades.

## Before you upgrade

1. **Everyone who checks the ledger upgrades first.** No new kind of row and no new column. But a whole number in the two
   number columns is now hashed as the database returns it, and more kinds are signed in the `abv3` form. Older checkers read
   both. They do not know that a replaced key's rows no longer count, so they can call a forged row clean. A customer replaces
   `twin_custody.py`, `canonical_fields.py`, `twin_detector.py`, `governance/authorized_by_attestation.py` and
   `governance/signet_attestation.py` together, and adds `readable_json.py` and `deadline.py`.
2. **Run `scripts/bootstrap_ledger.py` again**, as the owner. It adds two indexes if they are missing. Without them the answers
   are the same and every duplicate check reads the table. Building them blocks writing while it runs, so stop the workers.
3. **Stop every older worker before starting a new one.**
4. **Labels move.** The file that asks the governor changed, and its hash is part of every cassette's. New labels: mortgage
   `1.0.7`, banking `2.0.10`, IVR `2.0.15`, governed action `1.0.1`, Regulation B `1.0.5`, action custody `1.0.1`, stated
   figures and case facts `1.1.0`. **A cassette of your own needs a new version number too**, or the ledger refuses to start it.
   A binding precedent lens starts an empty pool under its new label.
5. **Give the jobs a way to check.** `obligation_supersession.py` and `loan_results.py` close nothing on a signed row they cannot
   check. Use SIGNET's registry and root key, which cannot sign, or else `ICEBERG_LEDGER_ATTESTATION_KEY`.
6. **Never make an old SIGNET key current again.** The writer refuses. Make a new one. See `DEPLOYMENT.md`.
7. Watch for two new answers: jobs set aside with `episode_not_vouched`, and log lines that start with `SECURITY:`. Both mean
   that somebody put a row in the ledger.

**Rollback.** Deploy the older build. Nothing stored was re-hashed and the indexes do no harm. Its label numbers are older, and
both labels stay bound, so it starts. It acts on false rows again. An older build also accepts an old key made current, so do
not turn keys while rolled back.

## Steps

| Step | What changed |
|---|---|
| 0 | Baseline |
| 1 | Figures and AI review: what was not checked no longer passes |
| 2 | No letter for a decision a person went against. Reasons on a line of their own |
| 3 | A start behind a held lock gives up and says who holds it |
| 4 | One time limit for each outside call. An answer that cannot be stored no longer loses a decision |
| 5 | Every reader asks whether this ledger wrote the row. Every named row is signed over its content. One rebuild of a row |
| 6 | Two places the attack scripts still got through |
| 7 | Guides corrected |
| 8 | Drafts of the assurance documents |
| 9, 10 | What passes B and C found |
| 11 | The ledger's format, for somebody else's checker |
| 12 | Both verifiers give a fault the same name |
| 13 | No reader stops at a row of an odd shape |
| 14, 15 | Documents, this record, and the owner's decisions |

## Pre-existing tests edited (rule 6)

| Test | Step | Edit |
|---|---|---|
| `test_cassette_version_labels.py`, `test_governance_harness.py`, `test_mortgage_cassette.py`, `test_rl_out_of_kernel.py` | 4 | The new labels and their hashes |
| `test_stated_figures.py` | 1, 4 | The recorded label and hash. `numbers_not_read` is now the list of those numbers, not a count |
| `test_case_facts_review.py` | 1, 4 | The recorded label and hash |
| `test_letter_release.py` | 5 | A forged decision no longer becomes "the latest decision", so the test that needs one in force asks for the row in force. Its helper takes an episode name |

The other edited files only gained tests. No test was removed, skipped or loosened.

## Tested

See the test report in [`INDEPENDENT_VALIDATION.md`](../assurance/INDEPENDENT_VALIDATION.md).

## Limits that remain

In short: whoever takes over the writer can have any false record signed. One database password can stop all writing. Some kinds
are not signed. The list is in [`PRODUCTION_READINESS.md`](../assurance/PRODUCTION_READINESS.md), sections 2 and 3, with the
owner's ten decisions in section 4, which are made and not yet built. GSA-815 uses an older commit and is not changed by this.
