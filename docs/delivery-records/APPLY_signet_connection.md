# Delivery record: signing through SIGNET

On `main` @ `70b4b3f`. Date: December 31, 2026. Off by default: a ledger that does not set the new variables signs,
checks and stores exactly as before.

The writer held the key that signs the ledger. Somebody with the writer and the database owner's login could rewrite
history, sign it again and seal the anchor again, and every check on the primary said OK (section 1 of
`docs/architecture/OUTSTANDING_SEPARATE_SIGNER_v1.md`, third line of its table). SIGNET holds keys for programs like
this one and logs each signature, and this repository did not use it.

## Before you upgrade

Nothing to do if you do not turn it on, with one exception: `requirements.txt` has one new line, SIGNET's client, from
a public repository. To turn it on, follow "Signing through SIGNET" in `sentinel_os/DEPLOYMENT.md`. It is one way.

## Steps

| Step | What changed |
|---|---|
| 1 | `governance/signet_attestation.py`: asks SIGNET for a signature, and checks one against SIGNET's registry. New row signature form `abv4`, new anchor version 2, and the witness knows both |
| 2 | The ledger, its writers and `verify_chain` use it. The signature column is 160 wide, widened by the bootstrap; no column was added. Every row SIGNET signs is signed over its content, also the kinds whose shared-key form covers the name alone. A shared signing key beside SIGNET is refused. After the first SIGNET row, a row or an anchor signed with the shared key does not count |
| 3 | The worker pauses while SIGNET is silent and stops when it refuses |
| 4 | `tools/verify_receipts.py` takes SIGNET's registry. `tools/signed_digests.py` lists what the ledger says was signed, for `signet match-log` |
| 5 | Documents and this record |

## What was run

EXECUTED, December 31, 2026, Python 3.12, PostgreSQL 16, Redis:

- The full suite: 2,823 tests (2,781 before, 42 new with the added dependency check), 2,822 passed, before main was merged in again. The one failure was
  the pre-existing test below, which asserts the old column width; with it updated, its file passes
- `Tests/test_signet_connection.py`, 42 tests, each against a real SIGNET process and a real database where it needs
  one. Each of 26 checks in the new code was removed in turn, and a test failed each time.
- Both repositories together, SIGNET under its own account: 154 signed rows, log and ledger match. Then, as the
  database's owner and the writer together, one old decision was changed, every later row signed again and the anchor
  sealed again. `verify_chain` said ok, `verify_receipts.py` said VERIFIED, and `signet match-log` reported 150
  signatures without a row.

- After merging main @ `6d40246` (custody of governed actions), one test more: those actions, sent through the worker's
  adapter, are signed through SIGNET as well.

One pre-existing test was edited (rule 6, step 2): `test_upgrade_widens_authorized_by_sig_from_64_to_96` in
`Tests/test_authorized_by_attestation.py` now expects the column to end at 160, not 96. Nothing else about it changed.

## Not done

- `docker-compose.yml` does not run SIGNET.
- Nothing schedules the comparison.
- SIGNET does not limit which kinds of row an account may have signed, does not check that a head extends the last one,
  and serves one machine.
- The Rust verifier in STACK-Kernel does not know `abv4`. GSA-815 pins an older commit and was not run.
- Not reviewed by anybody outside this session.
