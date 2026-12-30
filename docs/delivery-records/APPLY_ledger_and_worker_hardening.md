# Delivery record: ledger, worker and twin hardening (engine 1.2.0)

Branch: `claude/stoic-johnson-q6b3dr` (from `main` at `c69cd37`)

## Why

Several checks this repository describes ran only when someone ran them, or covered less than their
description. This run makes the ledger check itself at start-up, signs what the worker writes, widens the
code fingerprint to the files that decide, and corrects the documents where they said more than the code does.

## Before you upgrade

1. **Run `scripts/verify_ledger.py` on the real ledger and keep a copy of the anchor file, on the old
   version.** The new version compares the two and stops when they disagree. It is better to learn that first.
2. **Triggers and account.** The ledger refuses to start when an append-only trigger is switched off or
   altered, or when the runtime account could switch one off. `DEPLOYMENT.md` lists the messages.
3. **Anchor.** A ledger that already has rows and is given an anchor location for the first time needs
   `scripts/accept_and_reseal_anchor.py` once. One anchor path per ledger.
4. **Key rotation.** The old key must be in `ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS` before the new one is
   current. Otherwise the writer cannot check the anchor and stops, and every signed decision reports `unknown_key`.
5. **Labels.** Every cassette and lens needs a new version label. The shipped ones have theirs. A cassette or
   lens of your own does not: relabel it first. A new version of a Binding Precedent lens starts an empty pool.
   GSA-815 was not checked and shares this code.
6. **Queue.** Let the worker drain the queue before changing to the compose file with the volume.
7. **Twin.** A replica that is behind now reports `MISSING` rows once they are older than the agreed delay,
   where it used to read `CLEAN`.

8. **Everyone who checks the ledger upgrades first.** There are two new row kinds, `decision_attestation` (one,
   at the worker's first start) and `anchor_reseal`. The older `verify_chain`, `tools/verify_receipts.py` and
   twin detector do not know them and report them as altered. A customer running the twin detector needs the new
   `twin_custody.py`, `canonical_fields.py` and `twin_detector.py` before the worker is upgraded.

Rollback: nothing stored is re-hashed and no column was added, and an older build still loads the old labels. Its
own integrity check will report the new row kinds as altered (item 8); check with the new version's tools.

## Steps

1. Step 1 (`25f030a`): the append-only triggers and the runtime account are proved at every start
   (`governance/ledger_locks.py`), and `verify_chain` reports `UNLOCKED`.
2. Step 2 (`603e37d`): the head anchor is compared with the chain at every start and before every seal
   (`LedgerAnchorError`). `scripts/accept_and_reseal_anchor.py` records who went on and why.
3. Step 3 (`572a64d`): the worker signs every decision row under its service name; `decision_attestation` marks
   where that begins.
4. Step 4 (`b88f4e1`): an identical regulatory finding is recorded once.
5. Step 5 (`ac3937b`): Redis append-only file on a volume in `docker-compose.yml`.
6. Step 6 (`ce2df99`): `COMPLIANCE.md` and `README.md` say what the governor is sent.
7. Step 7 (`1ea26b7`): `twin_detector.py` compares rows newer than the replica's newest.
8. Step 8 (`69bb695`): fingerprint scope 2, source read from disk, unreadable source refused, new labels; and a decision a
   live lens blocks is recorded as a refusal. Three changes in one commit because each moves the code hash of
   every cassette and lens, and one label may name only one hash.
9. Step 9: version 1.2.0, `COMPLIANCE.md` re-read, changelog, this record.

## Pre-existing tests edited

| Test | Step | Edit |
|---|---|---|
| `Tests/test_empty_ledger_anchor.py`, `Tests/test_evidence_floor.py` | 1 | one line each: their stand-in cursor cannot answer the new trigger queries, so that check is stubbed |
| `Tests/test_cassette_version_labels.py` | 8 | the three recorded labels and hashes; one test added for the lens |
| `Tests/test_mortgage_cassette.py`, `Tests/test_rl_out_of_kernel.py`, `Tests/test_governance_harness.py` | 8 | the version label each one names |
| `Tests/test_binding_precedent_first_light.py` | 8 | it asserted that a blocked decision leaves no decision row; it now asserts the refusal row, and its three row counts include it. One test renamed to say so |

New test files: `test_ledger_locks.py`, `test_anchor_guard.py`, `test_signed_decisions.py`,
`test_blocked_and_retried_jobs_on_the_record.py`, `test_twin_detector_newer_rows.py`, `test_code_hash_scope.py`.
One test was added to `test_production_switch_wired.py`.

## Merge with the anchor fix (sentinel_os #211)

`main` took a second fix for the weakness of step 2 on the same day (`APPLY_head_anchor_not_replaced.md`). It warned on
a mismatch and let the writer go on; step 2 stops. Owner decision, December 30, 2026: stop.

- Kept from step 2: the stop at start and at every seal, the refusal of a missing anchor, and the recorded way on.
- Kept from #211: the old anchor is read, checked and replaced under the lock the appends use, so an older head cannot
  land over a newer one. Its test of simultaneous writers also passed without the lock in 5 runs, so that test does not
  prove the need for it.
- Removed: the `SECURITY WARNING` line and `_anchor_conflict`. The error takes their place.

Pre-existing test edited (rule 6), caused by step 2: `Tests/test_head_anchor_not_replaced.py`. Three tests that wrote
on after tampering now expect `LedgerAnchorError`, and still check that the row is saved, the anchor is untouched and
`TRUNCATED` stays. The restart test expects the start to be refused. The two tests that checked for no warning now
check for no error. The rotation test is unchanged.

Whole suite on the merged tree: 2483 passed, 0 failed, 6 skipped (Census key). ruff and bandit clean.

## Tested

Whole suite (`sentinel_os/` and `tools/`) on the code of step 8, on PostgreSQL 16 and Redis 7.0.15, split into parts
that each had their own database: 2441 passed, 0 failed, 6 skipped. The base commit gave 2354 passed, 0 failed, 6 skipped.
ruff clean, bandit clean. Steps 4 to 7 were tested together and not one by one. The new tests of steps 4, 5, 7 and 8
were also run against the code of step 3, where 31 of 38 fail; the other 7 hold behaviour that did not change.

The compose queue settings were also tried on a real Redis 7.0.15: five accepted jobs, one of them claimed, were
all there after the server was killed (`kill -9`) and started again.

## Not verified

- No deployed ledger, anchor or twin was touched. Item 1 above has not been run by anyone yet.
- The compose stack was not started as a whole. Its queue settings were tried on a Redis outside a container.
- Six BISG tests need a Census key and network access and were skipped, as before.
- GSA-815 was not read or run.
- `COMPLIANCE.md`: only the claims about files this run changed were re-read. Its verification stamp has not moved.

## Limits that remain

- Deleting the rows and the anchor file together is not caught on the primary. That needs an anchor off the host.
- One signing key signs everything, so whoever holds it can sign any row.
- A code fingerprint is a tripwire for undeclared change, not a defence against someone who controls the code.
  `COMPLIANCE.md`, "Fingerprint scope", lists what is outside it.
- These rows still carry no signature: `observed_event` rows, cassette bindings, notes of a refused duplicate,
  and rows written through the older `append` path.
