# Delivery record: a row that should name someone and does not is reported

Pull request sentinel_os #215, on `main` @ `6f3c306`. Date: December 30, 2026.

Owner decision (December 30, 2026): fix the forged approvals found by the security review of the same date.

## What was wrong

The ledger signs a row through the name in `authorized_by`, and the verifiers looked for a missing signature only where
there was a name. The hash chain has no key. A holder of the restricted database login (SELECT and INSERT, no key) could
insert a row that named no one, and it verified.

`APPLY_ledger_and_worker_hardening.md` (#210) closed this for decisions. It was still open, on that code, for a contract
approval, a supersession, a human selection, a lens insertion or removal, a floor or reviewer change, a bar entry, a
custodian checkpoint and an anchor reseal.

## What changed

Every writer of those kinds has always refused an empty name. `canonical_fields.ALWAYS_NAMED_KINDS` lists them, and
`twin_custody.nameless_row` reports one that names no one as `UNATTESTED`, from the first `attestation_policy` row on.
`verify_chain`, the witness and `tools/verify_receipts.py` share that function. No column, hashed field or row kind is
added, and the writers are unchanged.

## Steps

Steps 1 and 2 of this branch signed the decisions another way. #210 reached `main` first and covers more, so the merge
commit takes `main`'s version of every file and drops them. What is left:

| Step | What changed |
|---|---|
| 3 | `canonical_fields.py`, `twin_custody.py`, `governance/ledger_postgres.py`. New `Tests/test_always_named_kinds.py` (29 tests; 27 fail on `6f3c306`). |
| 4 | `COMPLIANCE.md`, `DEPLOYMENT.md`, the operations runbook (section 12.3), the `tools/verify_receipts.py` header, changelog, records index, this record. |

## Pre-existing tests edited (rule 6)

None.

## Limits that remain

- The rule sees a missing name or signature. A made-up signature needs the key to refuse: `verify_chain` and
  `tools/verify_receipts.py` hold it, and `twin_detector.py` walks the rows without keys.
- Base rows, cassette bindings, observed events, disclosures and contract ingest, egress and deletion rows may name no
  one, and are then unsigned.
- The signature shows that a holder of the service key wrote the row. It does not show that the named person approved it.
