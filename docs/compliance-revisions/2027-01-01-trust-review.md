# Trust review

January 1, 2027. Stamp: `main` @ `f7d4b6e`. The trust review (`docs/delivery-records/APPLY_trust_review.md`): the claims naming
the files below re-checked against the branch.

**Changed.** Supersession: refused on a row the ledger cannot say it wrote, and it stops a letter (`governance/ledger_postgres.py`,
`letter_release.py`). Authorizing identity: every named row is signed over its content (`governance/authorized_by_attestation.py`),
and the columns no hash covers are listed. Bindings: a copied name-only signature claims no label. Governor timeout: now a limit
on the whole call (`governance_decider.py`). Jobs that close obligations need a way to check a row (`loan_results.py`,
`obligation_supersession.py`). Known limitations point to `docs/assurance/`.

**Re-checked, no claim changes.** `cassettes/mortgage_cassette.py`, `cassettes/ivr_cassette.py`, `cassettes/banking_cassette.py`
and `regulatory_cassettes/cfpb_reg_b.py`: new version labels only. The fingerprint table names the first label of each scope, and
scope 2 still holds for the new ones. `epistemic/dit_gate.py`: only a real `True` passes. `governance/signet_attestation.py` and
`sentinel_worker.py`: what happens while the signer is slow. `obligation_sweep.py`, `twin_custody.py`, `twin_detector.py`,
`twin_probe.py`, `twin_shipper.py`, `tools/signed_digests.py`, `tools/verify_receipts.py`: false and malformed rows are left out
or named, and none stops them.
