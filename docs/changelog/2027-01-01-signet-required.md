# Production signs through SIGNET and no other way

With `FORTRESS_ENV=production` a ledger that writes refuses to start on a shared signing key. `docker-compose.yml` now runs
SIGNET: `docker compose run --rm signet-setup --ledger <name>` once, put the two settings it prints in `.env`, and take the root key
offline. `ICEBERG_LEDGER_ATTESTATION_KEY` is no longer used there. Commands that record what a named person did run with
`--user operator`. Nothing changes outside production. Delivery record: `APPLY_signet_required.md`.
