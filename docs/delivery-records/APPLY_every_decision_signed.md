# Delivery record: every governed decision is signed, and an unsigned one is reported

Follows `APPLY_head_anchor_not_replaced.md`. Date: December 30, 2026.

Owner decision (December 30, 2026): fix the forged decisions found by the security review of the same date.

## What was wrong

The ledger signs a claim, the row's `authorized_by`. The governance harness named no one on the decisions it wrote, so
none was signed, and `verify_chain` looks for a missing signature only where there is a claim. The hash chain has no
key. A holder of the restricted database login (SELECT and INSERT, no key, no anchor) could therefore insert an approval
that was never made, and `verify_chain` and the witness reported nothing. The next honest append sealed it into the
anchor. A supersession, human selection, contract approval or lens removal inserted with no name passed the same way.

## What changed

The harness names itself, `harness:governance`, on every decision, so the existing content signature (`abv3`) covers
each one. Both verifiers call one new function, `twin_custody.names_no_writer`, which reports as `UNATTESTED`:

- a decision that names no one, after the first decision signed as `harness:governance`;
- a row of another kind whose writer has always required a name, after the first `attestation_policy` marker.

`append_decision` refuses a decision that names no one once the first case applies, so a caller never writes a row that
would then be reported as a forgery. No column and no hashed field is added.

The cutover is the harness's own first signed decision, not the marker: chains hold honest decisions after the marker
that name no one, some of them after decisions a removed harness signed as `harness:production`.

## Steps

| Step | What changed |
|---|---|
| 1 | `governance_harness.py` names itself; `canonical_fields.py` holds the name and the always-named kinds; the rule in `twin_custody.py` and `governance/ledger_postgres.py`. New `Tests/test_every_decision_is_signed.py` (18 tests). Fourteen fail on the old code; the other four pin behaviour that must stay. |
| 2 | `COMPLIANCE.md`, `DEPLOYMENT.md`, `README.md`, the operations runbook (section 12.3), the `tools/verify_receipts.py` header, changelog, records index, this record. |

## Pre-existing tests edited (rule 6)

None.

## Behaviour to know about

- Stop writers of the previous version before starting this one, and do not go back to it on the same ledger. It writes
  decisions that name no one, and they would be reported.
- A caller of `append_decision` other than the harness must name someone on a ledger the harness has signed on.

## Not changed

- A forged decision inserted before the harness's first signed one, on a new ledger or before the upgrade, is not
  reported: it looks like an honest older row. Starting the rule at a marker would close this for new ledgers. It needs
  changes to existing tests that place unsigned older decisions after a marker, which rule 6 does not allow here.
- The rule sees a missing signature. A made-up one needs the key to refuse: `verify_chain` and `tools/verify_receipts.py`
  hold it, and `twin_detector.py` walks the rows without keys.
- Base rows, cassette bindings, observed events and disclosures may still name no one, and are then unsigned.
- The signature shows that a holder of the service key wrote the row. It does not show that a person approved anything.
