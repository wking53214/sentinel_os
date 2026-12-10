# Delivery record: per-customer custodian log chains and checkpoints kept outside the custodian

Branch `custodian-checkpoints`, from `main` @ `59114d7` (sentinel_os #183). Date: December 9, 2026.

SENTINEL ZERO GAP, Gate 2, first of two pull requests. Gate 0 (a read-only check of `main` @ `59114d7`) found three
problems in custody model D:

- N1. The custodian holds its own log key, so it could remove its newest records, or rewrite them, sign the result
  and pass the probe. Shown on `main`: a 3-record log cut to 1 record still verified.
- N2. The custodian's operator can revoke a customer's key and register one of its own (by design, `APPLY_custodian_enrollment.md`).
  The probe sees the swap only in the custodian's log, which N1 lets the custodian edit.
- N3. The log was one chain for all replicas, and the probe fetched only its own replica's records, so any record in
  between broke the check. Shown on `main`: one malformed request, sent with no credential, made the check fail.

## Owner decisions (December 9, 2026)

1. Check from outside, do not enforce inside (Gate 2, option A). A rule enforced by the custodian's own code does not
   bind a custodian that runs other code; a record held by someone else does.
2. Two pull requests. This one: per-customer chains, signed checkpoints, copies kept on both sides, and the probe's
   check against them. The next one: the customer's own key declaration in its twin, probe checks that cannot be
   skipped in production, and the Gate 2 wording split into "cannot secretly change the record" and "cannot read".

## Steps

| Step | What changed |
|---|---|
| 1 | `twin_custodian.py`: one hash chain per replica (`chain` on every record, `seq` and `prev_hash` per chain); a record naming no usable replica id goes on the custodian's own chain. `GET /audit-log?replica_id=` returns that replica's whole chain. `verify_audit_log` checks every chain it is given. Records written before the split have no `chain` field and verify as the one chain they were. Fixes N3. |
| 2 | `twin_custodian.py`: `GET /checkpoint?replica_id=` returns a checkpoint of the chain (`seq`, `head_hash`, `issued_at`) signed with the log key; issuing one writes nothing. `verify_checkpoint` and `check_checkpoints`: a shorter chain, a different record at a checkpointed position, two signed heads for one position, or a copy the log key did not sign is a finding; with a maximum age, so is a stale or missing copy. |
| 3 | `canonical_fields.py`: record kind `custodian_checkpoint` (`custodian_chain`, `checkpoint`) in the shared fixed form. `governance/ledger_postgres.py`: `record_custodian_checkpoint` keeps a copy only when the pinned log key signed it, keeps one that contradicts an earlier copy, writes nothing for a repeat of the newest copy, and names who ran it. |
| 4 | `twin_probe.py`: `fetch_checkpoint` (refuses a checkpoint the pinned key did not sign) and `keep_checkpoint_in_twin` (custody event `custodian_checkpoint`, signed by the customer's key). New `scripts/record_custodian_checkpoint.py --into twin|ledger`. |
| 5 | `twin_probe.py`: under model D the probe reads the copies in the customer's custody log and on the primary ledger (over `--feed-dsn`) and holds the replica's chain to all of them; findings make it non-conformant. New `--checkpoint-max-age`. With no copies and no age limit the verdict is what it was. Fixes N1 for everything after the first kept copy, and catches a custodian that shows two histories. |
| 6 | `twin_attestation_spec_v1.md` sections 7.1, 7.3, new 7.4, and 9; `DEPLOYMENT.md` schedule row; `COMPLIANCE.md` note; this record. |

## How the new rows are hashed (rule 3), for the owner's review

`custodian_checkpoint` is added to `CONTRACT_CANONICAL_FIELDS`, the existing per-kind fixed-form table the writer,
`verify_chain` and the twin all read, as `bar_commitment`, `bar_notice` and `reviewer_revocation` were. No column was
added and no second list was made. This reading of rule 3 is the one `APPLY_precedent_transparency.md` set out; if the
owner reads rule 3 as forbidding new entries in that table, the ledger copy needs another home and this step should be
revisited.

## Pre-existing tests edited (rule 6)

None. One correction inside this branch: step 4 first gave `Tests/test_custodian_checkpoint_twin.py` its own
PostgreSQL skip, and the repository's skip ratchet (`Tests/test_repository_ratchets.py`) refused it as a new skip
site. Step 5 replaces it with the shared `test_ledger` fixture, so the suite needs PostgreSQL the way every ledger
suite does and adds no skip site. The ratchet baseline was not edited.

## Tests

New: `Tests/test_custodian_checkpoints.py` (steps 1 and 2, no database), `Tests/test_custodian_checkpoint_ledger.py`
(step 3, real PostgreSQL: `verify_chain` and the twin recompute the new rows), `Tests/test_custodian_checkpoint_twin.py`
(steps 4 and 5, real PostgreSQL for the twin receiver: a custodian that shortens its log and restarts, and one that
signs two histories, are both caught through copies kept on both sides).

Full suite (`sentinel_os/` and `tools/`, real PostgreSQL and Redis, the twin live suite's OS identities
provisioned): `main` @ `59114d7` 2109 passed, 22 skipped; this branch 2137 passed, 22 skipped, 0 failed (28 new
tests, no new skip). ruff and bandit clean; `tools/doc_freshness.py` FRESH.

## Known limits

- A change the custodian makes before the first kept checkpoint is not caught. Setup is the one trusted moment.
- Two parties acting together (the custodian and whoever keeps the copies on one side) are outside what one side's
  copies can show. The copies on the other side still disagree with them unless both sides collude.
- Nothing runs `scripts/record_custodian_checkpoint.py` on its own. Without a schedule there are no copies, and the
  probe finds nothing unless `--checkpoint-max-age` is given.
- Checkpoints say nothing about reading. Under model D the custodian holds the decryption key and can read every row.
- A custodian with a log written before this change keeps those records as one legacy chain; fetched per replica they
  still break the check as they did before. No real custodian is known to run yet, so no migration is shipped; a
  custodian with an old log should start a new one.
- The twin copy is a custody event, so anyone holding the ship token can append one. That cannot hide anything: a
  copy only counts when the custodian's log key signed it, and a signed copy that disagrees with the log is evidence
  against the custodian whoever stored it.
