# Who a case comes from, and keys that can be cancelled

January 2, 2027. Stamp: `main` @ `d32b9e8`. `APPLY_evidence_trust.md`: the claims naming the files below re-checked against the
branch.

**Changed.** Authorizing identity: the system a case comes from can sign it, and a person can require that
(`governance/source_statement.py`, `sentinel_worker.py`). Forensic reconstruction: a decision seals what each of its events says
(`governance/event_coverage.py`). Human review: a key that submits cannot review (`api_server_v2.py`). Chain tamper-evidence: the
signer can run on another machine.

**Re-checked, no claim changes.** `governance/ledger_postgres.py`, `governance/counted_rows.py`, `twin_custody.py`: more is refused
and nothing less. `twin_detector.py`: the snapshot comparison is as described; it also checks signatures. `letter_release.py`: also
refuses a decision its source did not sign, where that is required. `docker-compose.yml`: one more setting for the command that
changes keys.
