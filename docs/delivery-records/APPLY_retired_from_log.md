# Delivery record: revoked and replaced keys are restored from the custodian's signed log at startup

Branch `harden-retired-from-log`, from `main` @ `2b23d30` (sentinel_os #194). Date: December 11, 2026.

Owner decision (December 11, 2026, option B): close the gap `APPLY_enrollment_list_read.md` reported, that deleting
`retired_keys.json` while the custodian is stopped brings every revoked key back at the next start.

## What changed

The retired list is a file, and every granted revocation and every granted key change is also a record in the
custodian's audit log, signed with the custodian's log key. At startup `CustodianState` reads the log it already reads
for chain heads and, for each such record whose signature verifies and whose key the list lacks, retires the key again
and rewrites the list whole. The list a normal start finds complete is not touched.

- A record without a valid custodian signature retires nothing, so a line appended to the log by someone without the
  log key cannot lock a customer out.
- A refused revocation (granted false) retires nothing.
- A truncated list still stops the start with an error, as before (fails closed).

## Steps

| Step | What changed |
|---|---|
| 1 | `twin_custodian.py`: module-level `_retirements_in`, and the startup read of the audit log restores missing retirements; module docstring sentence. New `Tests/test_custodian_retired_from_log.py` (7 tests): list deleted, list an old copy, key replaced then list deleted (old key cannot be listed back in), operator revocation, forged and unsigned lines retire nothing, a refused revocation retires nothing, a normal restart changes nothing. Four fail on the old code. |
| 2 | `COMPLIANCE.md` dated note and this record. |

## Pre-existing tests edited (rule 6)

None.

## What it does not do

Deleting the list and editing or removing the audit log together still brings a key back. Someone who can write to
the custodian's home can do that and can also replace its keys, so this narrows the gap to that case, it does not
close it. The customer's probe, with its kept checkpoints of the log, is what makes a rewritten or shortened log a
finding. `APPLY_enrollment_list_read.md` describes the list deletion as un-retiring keys; that record is kept as
written and this one supersedes it on that point.
