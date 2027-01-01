# Delivery record: limits on requests to the custodian

On `main` @ `d47911b`. Date: January 1, 2027. Closes the limit that `APPLY_precedent_phase2_fixes.md` (21),
`APPLY_customer_side_checks.md` and `APPLY_submission_job_ids.md` each recorded: no cap on the size or number of requests.

## Before you upgrade

- **Customer:** replace `twin_detector.py` first. It waits when the custodian says a minute is full. An older one reports
  the row as one it could not open, a false finding, but only past 12,000 rows in a minute; one detector made about 65 a
  second here. `twin_probe.py` reports the new counts; an older one still verifies the log.
- **Custodian:** replace `twin_custodian.py` and restart. State files and the request format are unchanged. A customer
  whose whole chain is over 64 MiB sealed needs `TWIN_CUSTODIAN_MAX_STATEMENT_BYTES` raised to ask for statements.

## Steps

| Step | What was wrong | What changed |
|---|---|---|
| 1 | Anyone who could reach the custodian could send a body of any size, and each refused request left a record that is kept for good. | Body size limits, a rate for each customer's signed requests, and an hourly number of refused requests logged in full, with the rest logged as a signed count. Four settings in `DEPLOYMENT.md`. `Tests/test_custodian_limits.py` |
| 2 | | Specification 7.6, `DEPLOYMENT.md`, `COMPLIANCE.md` stamp, changelog, records index, this record. |

## Choices worth knowing

- **A stranger cannot use up a customer's allowance.** The rate is counted after the signature and the nonce are checked.
  Refused requests have a number of their own for each registered replica and kind of request, so a flood of decrypts does
  not hide an attempt to register a key.
- **What a flood can hide.** Past 200 refusals of one kind in an hour, the next ones are known only by number, not by what
  they claimed. Grants, and failures of requests the customer signed for, are always logged in full.
- **The counts are not a finding.** Anyone can cause them, so a finding would let a stranger fail a customer's probe.

## Pre-existing tests edited (rule 6)

None.

## Tested

- The same 15 second flood by three clients against a real custodian process, with a customer decrypting throughout: the
  log grew by 13.8 MB before and 0.8 MB after, nearly all of it the customer's own grants. The customer's requests all
  succeeded at the same speed, and the log verified.
- A 70 MB body took the old process to 499 MB of memory. It is now refused unread, at 65 MB.
- The full suite in six parts on the final code: 2,604 distinct tests passed, none failed, 6 skipped (they need a Census key).
  The one slow file, `test_precedent_transparency_first_light.py`: still running when this was written; CI runs it.
- ruff, bandit and the `COMPLIANCE.md` freshness check pass.

## Limits that remain

- Connections, and reads of the log, are not bounded: that is for a proxy in front. The custodian listens on the local
  machine only unless one is put there.
- A body of the allowed size is parsed before its signature can be checked: 60 MB took 1.4 seconds and 434 MB of memory.
- A count not yet written is lost if the process is killed. The log still says the number was reached.
- The custodian rewrites its list of spent nonces on every signed request, so it slows as the list grows: 65 decrypts a
  second with none spent, 15 with 100,000. Not changed here.
