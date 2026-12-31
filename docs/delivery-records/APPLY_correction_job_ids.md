# Delivery record: job ids on corrections

On `main` @ `3ed324e`. Date: December 31, 2026. Closes the first limit of `APPLY_submission_job_ids.md`.

A declared correction runs under a job id of its own, `{episode_id}.correction.{digest}`, and its row held only the
`episode_id`. The customer's submission check could not tell which correction a row recorded, so a customer who
submitted one always got a finding, whether or not it was on the ledger.

## Before you upgrade

- **Any order works.** No row kind, column or version label is added or changed. An older checker still verifies the new
  rows, and goes on reporting corrections as `correction_not_identified`.
- **Customer:** replace `twin_detector.py`, `twin_custody.py` and `canonical_fields.py` together.
- **Feed credential:** the feed query now also reads `decision_output`. `ledger_reader` can read it; a narrower credential
  made by hand needs it added.
- **Only new corrections match.** Rows are never rewritten, so one recorded earlier stays `correction_not_identified`.

## Steps

| Step | What changed |
|---|---|
| 1 | The worker tells the ledger which job it is running, and the ledger seals `submission_job_id` in the hashed output of a correction, and of any decision whose job id is not its `episode_id`. The detector matches on it, with and without a decryption key. A caller that states the entry itself is refused. |
| 2 | Documents and this record. |

The second case in step 1 is a correction that reaches the worker before the original. It is recorded as a first decision,
and used to answer for the original, which the worker then refuses as a conflict. Now the correction is matched and the
original, which has no row, is the one reported.

**Why the worker tells the ledger and not the harness.** `governance_harness.py` is in every cassette's code hash, so an
edit there needs a new label for every cassette and lens. The id changes nothing about what is decided.

## Pre-existing tests edited (rule 6)

None.

## Tested

- `Tests/test_submission_job_ids.py` submits an original and two corrections at the ingress and runs them through the real
  queue, worker and ledger to the customer's detector, with and without a key: `CLEAN`, and a correction that never
  reached the ledger is reported under its own id. Against the code of `main` 7 of its 9 tests fail; all pass now.
- The rest of the suite, on the code of step 1, in parts with a database each: 2589 passed, 0 failed, 6 skipped
  (Census key). `Tests/test_precedent_transparency_first_light.py` was still running when this was written.
- ruff and bandit are clean. The code hashes of the shipped cassettes and lens have not moved.

## Limits that remain

- The check is on ids, not content. If the queue has forgotten a finished job, a correction is accepted under the plain
  episode id, which the first decision already answers for, so losing that correction would not be reported.
- A submission the worker refused, and a correction that changes nothing, have no decision row and are reported as
  `absent_everywhere`. `GET /job/{id}` says what happened to them.
- Without a decryption key the job id is the primary's word.
- GSA-815 was not read or run. It shares this ledger and worker code. The ledger adds the entry only to a decision whose
  `input_data` holds an `episode_id`; whether its records do was not checked.
