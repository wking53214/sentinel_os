# Delivery record: Binding Precedent pools scoped to a counterparty

Branch: claude/binding-precedent-counterparty

Source: the 2026-12-03 external review of main @ `77225ea`, item P0 "Define customer/tenant pool boundaries"
("Pool scoped by lens identity: it is not currently isolated per customer"). Owner's choice (2026-12-04): put the
customer label inside the lens, sealed into every decision's record, with the pool and the replay bound to it; and
make the lens registry refuse a second lens under a registered identity.

## What was true before

The production worker runs one deployment, with its own ledger, per client (`sentinel_worker.py`, "Config A"), and
the lens reads its pool only from that ledger, so in today's deployment one client's decisions could not reach
another's pool. Nothing enforced it: two clients' lenses with the same name and version, writing to one ledger (the
"Config B" the worker notes anticipate), would have shared one pool. The registry would also have replaced the first
lens with the second without a word.

## Steps

1. Step 1 (commit a841b5d): `regulatory_cassettes/binding_precedent.py`. A profile must name `counterparty_id`, the
   party whose decisions the pool holds (the word contract lenses use; "tenant" was rejected there on purpose).
   `profile_violations` refuses a missing, empty, untrimmed or `:`/`/`-bearing value. The identity becomes
   `regulatory:<counterparty_id>/<name>:<version>`, the same idea as the contract lens identity
   `contract:<counterparty_id>:<version>`. Because the pool, the sealed per-decision entry
   (`output.live_lenses[identity]`) and a reviewer's signature all already key on the identity, each now keys on the
   counterparty with no change to any row-reading function. `recheck_rows` raises `ValueError` for an identity that
   does not name the profile's counterparty. `get_config` raises for an unusable counterparty, so validation refuses
   such a lens and it can never be registered or inserted.
2. Step 2 (commit 18a6072): `regulatory_cassette_interface.py`. `RegulatoryCassetteRegistry.register` raises
   `ValueError` when a different lens claims an identity already registered; the first lens stays. Registering the
   same lens object again is still a no-op. `ContractCassetteRegistry` inherits this. `RegulatoryDeck.insert`
   already refused a second insertion of an active identity and is unchanged.
3. Step 3: `sentinel_os/COMPLIANCE.md` Last Updated stamp moved to `main` @ `77225ea` with these changes; this
   delivery record.

## Pre-existing tests edited (rule 6)

All in step 1, all because a profile without `counterparty_id` is now refused:

- `Tests/test_binding_precedent.py`: `PROFILE` gains `"counterparty_id": "acme_lending"`;
  `test_reference_profile_is_valid_and_hashable` now expects identity
  `regulatory:acme_lending/mortgage_precedent:1.0` (was `regulatory:mortgage_precedent:1.0`). Module docstring gains
  one bullet.
- `Tests/test_equal_footing.py`, `Tests/test_decision_row_names_live_lenses.py`,
  `Tests/test_binding_precedent_first_light.py`: `PROFILE` gains the same one line. Nothing else changed.

New: nine cases in `Tests/test_binding_precedent.py` (two counterparties on one ledger hold separate pools; six
unusable `counterparty_id` values refused; a review signed for one counterparty refused by another; `recheck_rows`
refuses a foreign or unscoped identity) and one in `Tests/test_regulatory_cassettes.py` (registry refusal).

## Not changed

- The lens is still not in `regulatory_cassettes.LENSES` and no worker inserts it. No deployed decision changes.
- No ledger column and no hashed-field list changed: the counterparty rides in the identity, which already keys the
  entry inside the hashed `output` mapping.
- Rows written by the first-light lens before this change (test data only; the lens never ran in production) sit
  under the old unscoped identity and are not read by a scoped lens. That is the intended separation.
- The comparison and the ledger write are still not one transaction (review item P0, concurrency). Separate work.
- Who assigns `counterparty_id` in a deployment, and how the worker would read it, is left to the integration step.

## Verification

Local run with the CI setup reproduced (native PostgreSQL 16 with the iceberg role and database,
`scripts/twin_ensure_services.sh`, a throwaway TLS cert, run as root), `python -m pytest . ../tools` from
`sentinel_os/`:

- after step 1: 1418 passed, 22 skipped, 0 failed (main's CI: 1409 passed, 22 skipped; plus nine new cases);
  the first-light suite ran on the real database, not skipped;
- after step 2: one run reported 6 failed and 12 errors; an immediate rerun gave 1419 passed, 22 skipped, 0 failed.
  The failing run's names were not captured, so the cause of that one-off is not established. CI is the authority.
- after step 3: 1419 passed, 22 skipped, 0 failed.
- `ruff==0.15.22 check .`: clean. `bandit` on both changed modules: exit 0.
- `tools/doc_freshness.py`: FRESH after step 3.
