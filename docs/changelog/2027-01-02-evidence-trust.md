# The system a case comes from can sign it, and a stolen key can be cancelled from a row on

A source registered with `scripts/evidence_source.py` signs its cases with a key of its own. Once a person turns the `source` floor
on, a case nobody signed is refused, and every checker names one that got onto the ledger. It shows who said it, not that it is
true. `scripts/signet_keys.py` changes or cancels a SIGNET key, `deploy/separate-signer/` runs SIGNET on another machine, and
`ICEBERG_REVIEWERS` names the API keys that may review and not submit: **in production nobody can review over HTTP until it is set.**
Upgrade every checker first, then all workers at once. Delivery record: `APPLY_evidence_trust.md`.
