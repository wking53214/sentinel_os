# Delivery record: job ids in the customer's submission check

On `main` @ `6e8251d`. Date: December 31, 2026.

An outside assessment of `6e8251d` listed what was still open. Each point was checked against the code first; this run
fixes the ones that needed no decision about who signs what.

## Before you upgrade

- **Customer:** replace `twin_detector.py` and `twin_custody.py` together. Nothing changes on the primary, in the shipper
  or in a replica: rows already shipped are matched too.
- **Feed credential:** the feed query now also reads `record_kind`, `input_data` and `replaces_hash`. `ledger_reader` can
  read them; a narrower credential made by hand needs them added.
- **Custodian:** replace `twin_custodian.py` and restart. State files and the request format are unchanged.

## Steps

| Step | What was wrong | What changed |
|---|---|---|
| 1 | The worker seals a job's id as `episode_id`; the detector looked for `call_sid`. With a submission record, every job the worker had recorded read as `absent_everywhere`, the name for a job dropped before the ledger, so a real drop could not be told from the noise. | A first decision with no `call_sid` answers for its `episode_id` (`twin_custody.hashed_job_id`). A submitted correction whose episode has a correction on the primary is `correction_not_identified`. `Tests/test_twin_detector_job_ids.py` |
| 2 | A refused request to the custodian was logged at whatever length it claimed, in a log that is kept for good. | Each logged value is cut at 1000 characters and says how long it was. `Tests/test_custodian_log_stays_readable.py` |
| 3 | The README said the CNS check had not been rerun against the pinned v5.0.0. | Rerun: nothing missing, no drift. The README says so and what the check covers. |
| 4 | | Specification, failure taxonomy, runbook 12.5, `COMPLIANCE.md`, changelog, records index, this record. |

## Why corrections are not matched by episode id

A correction's job id is `{episode_id}.correction.{digest}`, and its row holds only the `episode_id`. Matching on that would
let the first decision, or another correction, answer for a correction that was dropped. So it is reported, by a name that
says what is and is not known. The verdict stays `FINDINGS` for a customer who submitted a correction, as it was before.

## Pre-existing tests edited (rule 6)

None. Step 2 adds two tests to a file that already existed.

## Tested

- The new tests against the old code: 16 fail. Against the new code: all pass.
- The live twin suite (21) and the other test files that touch the twin (1321) pass.
- The full suite was not run locally as one run; the pull request's CI runs it.

## Limits that remain

- **Corrections.** To match them, the worker would have to seal the job id in the decision's hashed `output`. That changes
  what is written, so it is an owner decision, and it would cover only corrections written after it.
- The check is on ids. If the queue has forgotten a finished job, a changed resubmission or a correction can be accepted
  under the plain episode id; the first decision then answers for it.
- Without a decryption key the job id is the primary's word, from the feed or the clear label.
- The custodian still puts no cap on the size or number of requests, only on what one of them leaves in the log.
- `cassette_binding` rows are written with no name or signature, though the harness has a service identity, and the first
  one for a version decides which code may use it. Whoever may insert rows could bind a version before the service does,
  which would make the real one refuse to start. Not changed here.
