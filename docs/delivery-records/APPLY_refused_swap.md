# A refused cassette swap leaves the current cassette governing

Date: 2027-01-01. Requested by the owner after a trial with five made-up industries found it.

## What was wrong

`GovernanceHarness.swap_cassette` put the new cassette in place and then asked the ledger to bind it. If the ledger
refused (changed rules under a version label already used) or the write failed, the caller got the error and the harness
kept the refused cassette. A caller that caught the error and went on ran the next case under rules that are not bound.
In the trial a case that should have gone to the governor was not reviewed and left no decision row.

Nothing in this repository calls `swap_cassette` outside the tests: the worker fixes its cassette at startup. A program
of its own that swaps while running could have been affected.

## What changed

| Step | Change |
|---|---|
| 1 | The binding comes first; the cassette is replaced only when it holds. New version labels, because `governance_harness.py` is part of every cassette's code hash: mortgage 1.0.5, banking 2.0.9, ivr 2.0.13, Reg B lens 1.0.2. |
| 2 | Documents and this record. |

The ivr label skips 2.0.12, which GSA-815's own IVR cassette has used. No cassette's rules changed.

## Pre-existing tests edited (rule 6)

The version label only, in step 1: `test_cassette_version_labels.py` (with the code hashes), `test_governance_harness.py`,
`test_mortgage_cassette.py`, `test_rl_out_of_kernel.py`.

## Tested

- New test, two cases (a used label with changed rules, a failed ledger write): both fail on the old code and pass now.
- The whole suite in parts, each with its own database: 2769 passed, 0 failed, plus the separate BISG run (16 passed, 6
  skipped: they need a Census key). `Tests/test_precedent_transparency_first_light.py` (12 tests) passed
  separately.
- ruff and bandit are clean.

## Deploying and rolling back

No database change. A worker binds the new label at its first start. Rolling back loads the old label, which the ledger
already knows.

## Not covered

- GSA-815 has swap code of its own, which was not changed or tested here.
- A cassette object changed in place after it was bound is not noticed by the harness.
