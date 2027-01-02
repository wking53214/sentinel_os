# SIGNET required in production

January 1, 2027. Stamp: `main` @ `2982b27`. `APPLY_signet_required.md`: the claims naming the files below re-checked against
the branch.

**Changed.** Chain tamper-evidence: in production a ledger that writes signs through SIGNET and does not start otherwise
(`governance/signet_attestation.py`, `governance/ledger_postgres.py`), and `docker-compose.yml` runs SIGNET. It said "off by
default, not in `docker-compose.yml`". SIGNET is on the writer's machine there, so whoever runs that machine controls both.

**Re-checked, no claim changes.** `scripts/bootstrap_ledger.py`: it also refuses to hold SIGNET's socket in production.
