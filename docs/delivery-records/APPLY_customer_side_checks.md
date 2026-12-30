# Delivery record: the customer's own checks

On `main` @ `8011b58`. Date: December 30, 2026.

Owner decision (December 30, 2026): fix the customer protections found by the security review of the same date, after
checking each against `main` as it stood (`31d81d5`). All four were still open there.

## Before you upgrade

- **Custodian:** replace `twin_custodian.py` and restart. State files and the request format are unchanged. A client
  whose `aad` names another replica or row than its signature now gets `422`; `twin_detector.py` never sent one.
- **Customer:** replace `twin_detector.py` and `twin_custody.py` together. A replica that reads `CLEAN` today can report
  `FINDINGS` for rows that were already missing, relabelled or deleted.
- **Clocks:** a primary whose clock runs ahead of the customer's by more than the SLA shows its newest rows as `MISSING`
  until they arrive.

## Steps

| Step | What was wrong | What changed |
|---|---|---|
| 1 | The signature on `/decrypt` covered the replica and row, and the envelope was opened in a slot the request named beside them. A customer holding a copy of another's envelope could read it, logged as a read of its own row. | `twin_custodian.py` builds the slot from the signed ids. A malformed signature or envelope is a logged refusal; some were a 500 with no record. `Tests/test_custodian_decrypt_slot.py` |
| 2 | A refused request was logged with what it claimed. NaN or an unpaired surrogate could not be served, so `/audit-log` failed for that customer for good. `/decrypt`, `/register-replica`, `/revoke-key` and `/sign-statement` could each do it. | One guard where the log is written (`_loggable`). The log is served as ASCII JSON, so one already broken is readable again and still verifies. `Tests/test_custodian_log_stays_readable.py` |
| 3 | A withheld row was `PENDING` by the primary's own timestamp, which no hash covers. Dated ahead, it stayed so and the verdict was `CLEAN`. | A row dated further ahead than the SLA is `MISSING`; so is one older than a row the replica has held past the SLA; so is a submission the customer made longer ago than the SLA. |
| 4 | The submission record was held to the `call_sid` sent beside the envelope. Any row relabelled with a dropped job's id answered for it. | With deep verification only the `call_sid` a row's hash covers counts (`twin_custody.hashed_call_sid`), and a contradicting label is `DIVERGE` / `call_sid_not_the_rows`. |
| 5 | Links were compared only between adjacent ids, so a row deleted before it shipped left no trace without a key. | Every pair is compared unless the feed shows a row in between. |
| 6 | | Specification, failure taxonomy, runbook 12.5, `COMPLIANCE.md`, changelog, records index, this record. |

Steps 3 to 5 are in `twin_detector.py`, tested in `Tests/test_twin_detector_withheld_rows.py`.

## Pre-existing tests edited (rule 6)

None.

## Limits that remain

- Without a decryption key, a relabelled row is not caught: the clear `call_sid` is all the detector can see.
- The newest rows can be held back for as long as the operator keeps re-dating them, when nothing newer ships. The
  submission record is what catches that.
- **The submission check does not fit the current worker.** `GovernanceHarness` seals a job's id as `episode_id` and
  the detector looks for `call_sid`, so every such job reads as `absent_everywhere`. This was so before; it is a
  false alarm and hides nothing. Matching on `episode_id` needs a decision on corrections, whose job ids differ from it.
- The signature on `/decrypt` does not cover `current_hash`. Adding it would change the request format, and the slot
  already binds the replica and the row.
- The custodian puts no cap on the size or number of requests, so its log can still be filled.
