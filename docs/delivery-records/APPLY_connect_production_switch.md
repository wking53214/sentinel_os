# Delivery record: connect the container to the production switch

Branch: fix/connect-production-switch (from `main` at `321afa6`)

## Why

The repo's production switch is `FORTRESS_ENV=production`. `api_key_auth.py`, `governance/ledger_postgres.py` and
`sage_k/` read it. The Dockerfile set `ICEBERG_ENV=production`, a name no code reads. Run bare, the image started the
ingress with no API-key guard on the submit, job and queue routes and printed a generated development key (EXECUTED
2026-12-11 against `321afa6`: guard count 0 with the image's own environment, refusal with `FORTRESS_ENV=production`).
Compose was protected only by its separate `ICEBERG_REQUIRE_API_KEYS`. The two developer-only overrides also only
warned under the real switch.

## Steps

1. Step 1 (`5f824dc`): `Dockerfile` sets `FORTRESS_ENV=production` instead of the unread `ICEBERG_ENV`.
   `docker-compose.yml` states `FORTRESS_ENV: production` for the ingress and the worker. New
   `Tests/test_production_switch_wired.py` reads both files as shipped and starts the ingress with exactly the
   image's own environment and no keys; it must refuse and print no key. Three of its five cases fail on the old
   Dockerfile.
2. Step 2 (`ca65ff9`): `PostgreSQLLedger` refuses to start under `FORTRESS_ENV=production` with
   `ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE` or `ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE` set, naming the variable,
   before any database connection. `conservation_boundary_waived` and `enforcement_required` also ignore the
   overrides in production, so nothing else can switch them off. A small helper, `dev_override_set`, was added to
   `governance/authorized_by_attestation.py`. New `Tests/test_production_refuses_dev_overrides.py`.
3. Step 3: docs. `README.md`, `sentinel_os/README.md`, `DEPLOYMENT.md`, `.env.example`, `conservation/CONFORMANCE.md`,
   `COMPLIANCE.md` (claim re-read and a dated note, which also refreshes the doc-freshness gate), `docs/CHANGELOG.md`,
   and this record.

## Pre-existing tests edited

One, caused by step 2: `Tests/test_ledger_anchor_required_in_production.py::test_production_with_an_anchor_starts_and_anchors_its_head`
now also clears `ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE`, which the suite's `conftest.py` sets for every test and a
production profile no longer accepts. Run unedited it fails with the new refusal and for no other reason. Nothing else
in the test changed.

## Not changed

- Outside `FORTRESS_ENV=production` every behaviour is as before, including both overrides and the development key.
- `conftest.py` still sets the conservation override for the suite. Tests that use a production profile clear it.
- `start_production.sh`, `smoke_test.sh` and `load_test_live.py` still point at removed files. Not part of this change.
- No container build was run here (no Docker in the sandbox). The Dockerfile change is a one-line environment name;
  the tests check the file as written and run the ingress with that environment.

## Behaviour change to know about

Any program run from the image is now a production profile. An audit script run inside the container
(`scripts/verify_ledger.py`, for example) needs `ICEBERG_LEDGER_ANCHOR_PATH` set, and a machine with either developer
override in its environment will see the ledger refuse to start. This is the intent. A person running the image on a
laptop for a demo, with no keys, now gets a refusal and must set `ICEBERG_API_KEYS`, or override `FORTRESS_ENV`.

## Verification (2026-12-11, Python 3.13, Postgres 16, Redis)

- Every test file touching the changed paths (13 files): 192 passed. Full suite result recorded in the pull request.
- `ruff check .`: clean. `bandit -r . -c bandit.yaml`: exit 0.
- Breaking each of the three guards on purpose fails 12 of the 21 new override tests; restored, all pass.
