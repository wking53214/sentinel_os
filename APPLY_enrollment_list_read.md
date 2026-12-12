# Delivery record: the custodian refuses a pipe or a directory at the enrollment list path

Branch `harden-enrollment-list-read`, from `main` @ `f007632`. Date: December 11, 2026.

Source: the independent re-review of the two P0 fixes (December 11, 2026) closed both flaws and left the live edge
cases unrun (simultaneous enrollments, every permission and link variant while the custodian is running). Running
those edge cases found two small weaknesses in how `twin_custodian.load_enrollment` opens the operator's list. Neither
let a key in; both are failures of the refusal itself.

## What was wrong

- A pipe (FIFO) left at the list path made the open call wait for a writer. `enroll` reads the list while holding
  the custodian's lock, and `usable_key` takes the same lock, so every decrypt and statement request queued behind it
  until something wrote to the pipe.
- A directory at the path opened, then failed in `os.fdopen` outside the handler. The request ended in an unhandled
  error: no 503, no log entry for the refused registration, and the descriptor was left open.

Both need write access to the custodian's own home or to the configured list path, which the custodian's operator
already has. The change makes the refusal behave like every other unusable list; it does not add a new trust claim.

## Steps

| Step | What changed |
|---|---|
| 1 | `twin_custodian.load_enrollment`: opens with `O_NONBLOCK` as well as `O_NOFOLLOW`, checks the file type from the open descriptor before anything is read, closes the descriptor on refusal. New `Tests/test_custodian_enrollment_list_read.py` (4 tests): a pipe is refused at once and logged, a pipe does not hold the lock other requests need, a directory is refused and logged, repeated refusals leak no descriptor. |
| 2 | `COMPLIANCE.md` dated note and this record. |

## Pre-existing tests edited (rule 6)

None.

## Checked and not changed (reported for the owner)

- Deleting `retired_keys.json` while the custodian is stopped un-retires every revoked key at the next start, and a
  truncated file stops the start with an error. The second fails closed. The first cannot be told from "no key has
  been revoked yet", so it stays an operator-access limit: whoever can edit the custodian's home can also rewrite its
  keys and log.
- A key removed from the enrollment list after it registered stays registered until it is revoked. Removing it from the
  list stops a future registration only.
