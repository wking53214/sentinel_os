# Delivery record: signed contract, deletion and disclosure records

On `main` @ `048fc0d`. Date: January 1, 2027.

With nothing but the restricted database login, one false `contract_deletion` row turned a retention finding from
`overdue` to `deleted_on_time`, and both checkers called the chain sound
(`docs/architecture/ATTESTATION_COVERAGE_REVIEW_v1.md`). The login was also held by a program that only reads.

## Before you upgrade

1. **Everyone who checks the ledger upgrades first.** There is one new row kind, `evidence_attestation`, written once at
   a writer's first start. Older checkers report it as altered. A customer replaces `twin_custody.py`,
   `canonical_fields.py` and `twin_detector.py` together.
2. **Stop every older worker, and any job that records contract events.** What an older one records after that row is
   `UNATTESTED`, and no report counts it.
3. **Run the bootstrap before the first start**, with `ICEBERG_LEDGER_READONLY_PASSWORD` set. The new version refuses a
   database where the runtime account may still choose a row's number.
4. **The twin shipper needs the read-only login.** It does not fall back to another one.
5. **GSA-815 was not run against this.** It pins an older commit, so nothing changes for it until it moves.

Rollback: nothing stored is re-hashed and no column was added. Run the older version's own bootstrap before starting it,
because it checks the older form of the grant. Its checker reports the new row as altered.

No version label changes: none of the edited files is in a cassette's code hash.

## Steps

| Step | What changed |
|---|---|
| 1 | A read-only account (`ledger_readonly`). The bootstrap makes it, the twin shipper requires it and refuses a login that can do more than read, and the customer's detector should use it. |
| 2 | The runtime account may no longer choose a row's number (nor, from step 5, its time). Step 3 judges rows by whether they come after a marker, so a row filed under an old number would have escaped it. |
| 3 | From an `evidence_attestation` row on, `contract_ingest`, `contract_egress`, `contract_approval`, `contract_deletion` and `regulatory_disclosure` rows need a name and a signature over their content (`abv3`, the format decisions use). One without is `UNATTESTED` in `verify_chain`, in the witness and in `tools/verify_receipts.py`, and the reports leave it out with a `SECURITY` log line. |
| 4 | The ledger seals the ids of a decision's events into the decision's hashed output. `verify_chain`, `scripts/verify_ledger.py` and the customer's witness name an event row that no decision lists. A report, never a failure. |
| 5 | What the reviews broke, closed in two commits (next section). |
| 6 | Documents and this record. |

Step 2 was not in the plan. Step 3 does not hold without it.

## What the reviews broke

A separate reviewer (another instance of the same assistant, so not outside validation) attacked the work twice with
the restricted login alone. Each of these worked on the version attacked, and each now has a test:

| Attack | Result then | Now |
|---|---|---|
| A later `contract_ingest` for the same id, with a made-up signature | `overdue` became `within_term` | A row that cannot be checked never replaces one that can |
| A signature that is not ASCII, or a body that is not an object | Every report on that counterparty raised an error, for good. A marker row like that stopped the next start | A finding like any other. The customer's checker and the offline tool name the row too, where they used to crash |
| A row that takes its number first and is committed later, carrying a real revocation's signature | The real revocation was read as a copy, so the approval looked live | A row counts only when its hash is the hash of its content. That hash is unique, so there are no copies to look for |
| A forged deletion, and later a key replaced without listing the old one | The forged row counted again | The old key's marker still counts where that is the careful reading |
| A row added between a decision and its events | Real events were reported as unlisted | The sealed list holds wherever the event sits |
| A false arrival dated the year 9999 | Every retention report on that counterparty raised an error | An arrival that cannot be checked and has an impossible date is left out |
| A row with a date Python cannot read (the year 20000) | No writer could start again, and no contract report ran | The runtime account cannot set a row's time |
| A number thousands of digits long in a row's JSON | The same. Older than this change, but step 3 gave it a new way to stop a start | Read as a value that says it cannot be read, which is a finding about that row |
| A false arrival planted before the real one, and later a key replaced without listing the old one | `overdue` became `within_term` | Among arrivals that cannot be checked the earliest date counts |

## Choices

- **A row whose caller names no one is named after the program**, `sentinel_os:record_contract_deletion` for example.
  Refusing it would have broken callers that leave the name out today. The name says which program wrote the row. It is
  not a person's approval.
- **The marker is written at every writer's start**, not before the first such row. Otherwise a forged row could come
  first, when nothing had said that signing had begun.
- **A row signed with a key this ledger does not hold is used in the careful direction only.** It may be real, its key
  rotated out and not listed. It can add a duty (data arrived, data left) and never remove one (data was deleted, or may
  leave), and such a revocation stops its approval. Of arrivals it counts only when no proven row
  records that id.
- **Events are reported, not signed.** The decision's own signature now covers the list, so no event row needs one.

## Pre-existing tests edited (rule 6)

| Test | Step | Edit |
|---|---|---|
| `conftest.py`, `test_twin_live.py` | 1 | the live twin setup makes and uses the read-only account |
| `Tests/test_runtime_only_writer.py` | 1 | `test_the_twin_shipper_never_takes_the_owner_login` expects the read-only login |
| `Tests/test_runtime_only_writer.py` | 3 | one more row in an export |
| `Tests/test_anchor_guard.py`, `Tests/test_head_anchor_not_replaced.py`, `Tests/test_verdict_receipts.py`, `Tests/test_signed_bindings.py` | 3 | one more row in counts and lists of rows |
| `Tests/test_always_named_kinds.py` | 3 | the new kind in the list, the new last row, and a disclosure whose caller names no one now carries the program's name |
| `Tests/test_authorized_by_attestation.py`, `Tests/test_verdict_receipts.py` | 3 | the ledger starts under one key and the test switches to another, so the first is now listed as previous, as a real rotation must. One test that imitates a ledger older than signatures empties it first |
| `Tests/test_cns_decision_hardening.py`, `Tests/test_verify_receipts_unkeyed_tail.py` | 3 | the offline tool is given the key the ledger started under |
| `test_verify_ledger_readonly.py` | 3 | its stand-in ledger stubs the second marker as well as the first |
| `Tests/test_empty_ledger_anchor.py` | 4 | the new `unlisted` heading in the empty report |

## Tested

- The original attack, rerun against the new code: retention stays `overdue`, the forged row is named in the log and
  fails `verify_chain`.
- Each attack in the table above has a test that fails on the code it worked on and passes now.
- `Tests/test_signed_evidence.py` (60), `Tests/test_event_coverage.py` (17), `Tests/test_readonly_account.py` (25) and 5
  more in `Tests/test_runtime_only_writer.py` are new.
- The whole suite on the final code, in parts with a database each: 2767 passed, 0 failed, plus the separate BISG run (16
  passed, 6 skipped: they need a Census key). `Tests/test_precedent_transparency_first_light.py` (12 tests, about 9
  minutes) passed on the code of step 4; on the final code it is left to CI.
- ruff, bandit and pip-audit are clean.
- Not run here: `scripts/check_compose_boundary.sh`, which needs Docker. CI runs it.

## Limits that remain

- **Whoever holds the signing key can still forge any of these**, and the worker holds both the key and the login. A
  test says so (`test_somebody_who_holds_the_key_too_is_not_stopped`). Only the separate signer changes that.
- A signature says this ledger's key signed the record. It does not say the data was deleted.
- A customer checks that a signature is present and covers the content. They cannot check that it is genuine, because
  the key that checks can also forge.
- Somebody who may insert rows can still be a nuisance: a forged row makes `verify_chain` report for good, a forged
  revocation stops an approval until a new one is recorded, a made-up key can add an arrival or a departure that never
  happened (logged as not proven), and a false event under the id of an event not yet recorded
  still gets the real decision refused.
- A row added in a transaction that was open while the marker was written can land before it. That is possible once.
- **Retiring a key, or dropping it, makes the real deletions and approvals it signed stop counting.** Reports then read
  `overdue` and nothing may leave. That is the careful side. Keep a key that was merely replaced in `..._KEYS_PREVIOUS`.
- A marker forged before the upgrade, with a made-up key, makes honest unsigned deletions and approvals written after it
  stop counting. It errs the same way, and `verify_chain` names the row.
- A program that reads the table with its own connection (the twin shipper) still stops at JSON it cannot read.
- The read-only account is checked for rights on the table, not for a function the owner made that writes on a caller's
  behalf. The bootstrap lists such functions under `review`.
- Rows from before the marker are judged as they always were.
- Still without a signature: `observed_event` rows (reported instead), notes of a refused duplicate, rows from the older
  `append` path, and harm and shadow-run rows whose caller names no one.
- `obligation_sweep.py` and `sealed_demographic_channel.py` still use the owner's login.
