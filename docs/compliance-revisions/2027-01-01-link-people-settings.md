# Link, people, settings

January 1, 2027. Stamp: `main` @ `ff524bc`. `APPLY_link_people_settings.md`: the claims naming the files below re-checked against
the branch.

**Changed.** Append-only by trigger: the database also refuses a row that does not link to the newest one, and what the restricted
role can still do is stated (`ledger_immutability.sql`, `governance/ledger_locks.py`, `governance/ledger_postgres.py`).

**Re-checked, no claim changes.** `canonical_fields.py`, `governance/authorized_by_attestation.py`,
`governance/signet_attestation.py`, `twin_custody.py`, `tools/signed_digests.py`: where SIGNET lists a purpose for it, a person's
act holds only under that purpose's key. SIGNET stays off by default, and the identity in `authorized_by` is still a name the
writer gives. `api_key_auth.py`, `obligation_sweep.py`, `sealed_demographic_channel.py`, `twin_probe.py`, `sage_k/`: a `FORTRESS_ENV` nobody knows
stops them.
