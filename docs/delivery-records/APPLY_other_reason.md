# A denial reason of "Other" with nothing after it is flagged

Date: 2027-01-01. Requested by the owner after real public mortgage data went through the worker.

## What was wrong

The Regulation B reason screen starts every reason at a passing score and lowers it for words on its list. "Other" was not
on the list, so it passed as specific, in the worker and in the fair lending test.

## What changed

| Step | Change |
|---|---|
| 1 | "Other", "Others" and "Other reason(s)", alone or with an empty "specify" line, are placeholder reasons. "Other: recent bankruptcy" still passes. The change is in the Reg B lens profile only, so only the lens has a new label, 1.0.3. |
| 2 | Documents and this record. |

Each recorded reason is screened by itself, as before, so "Collateral" plus "Other" is flagged for the "Other".
A lens built with `block_on_placeholder=True` now blocks on it too. Nothing in this repository builds one outside the tests.

## Pre-existing tests edited (rule 6)

`test_cassette_version_labels.py`, step 1: the lens label and its code hash, nothing else.

## Tested

- New test, 14 reasons: the 9 that should be flagged fail on the old code; all 14 pass now.
- Public 2024 HMDA data for Franklin County, Ohio, through the fair lending test: 8732 denials, 850 flagged for "Other"
  (418 give it alone, 432 beside another reason), 0 before. The 8 with no reason at all are flagged as before.
- 9000 of those decisions through the real worker, with a stand-in governor: 2560 denials recorded, 267 flags written to the
  ledger, and both checkers pass.
- The whole suite in parts, run at the same time: 2794 passed, 1 failed, plus the separate BISG run (16 passed, 6 skipped:
  they need a Census key). The failure was a dropped connection in an API speed test
  (`test_L14_throughput_floor_with_noncontending_generator`) while ten parts shared four processors. That file then passed
  three times out of three by itself, and it does not use the file this change touches.
- ruff and bandit are clean.

## Deploying and rolling back

No database change. A worker binds the new label at its first start. Rolling back loads 1.0.2, which the ledger already
knows. Rows already written are not screened again.

## Not covered

- The screen still works from word lists. Random letters pass, and so does a bare number such as the HMDA code 9, which
  means "Other".
- A flag is a prompt for a person to look, not a finding that a notice was unlawful. HMDA reasons are a public summary;
  the lender's own notice may say more.
