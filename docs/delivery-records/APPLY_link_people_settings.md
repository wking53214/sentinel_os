# Delivery record: the link checked at insert, people signed apart, settings that stop a start

On `main` @ `ff524bc`. Date: January 1, 2027. Three of the owner's ten decisions of that day, numbers 5, 6 and 10 in section 4 of
[`PRODUCTION_READINESS.md`](../assurance/PRODUCTION_READINESS.md).

## Before you upgrade

1. **Everyone who checks a ledger signed through SIGNET upgrades first.** An older checker does not know the third purpose and
   calls a person's row unsigned or unknown. A customer replaces `twin_custody.py`, `canonical_fields.py`,
   `governance/authorized_by_attestation.py` and `governance/signet_attestation.py` together.
2. **Stop the workers and run `scripts/bootstrap_ledger.py` again**, as the owner. It installs the link check. Without it the new
   worker refuses to start and says what is missing.
3. **Read `FORTRESS_ENV` on every machine.** A name other than the eight in `DEPLOYMENT.md` now stops the start.
4. With SIGNET: add the purpose `sentinel-ledger-person` with its own key, publish the registry, set
   `ICEBERG_LEDGER_SIGNET_MIN_VERSION`, run worker and ingress under different accounts, start the worker first. A ledger that
   already holds a person's row signed by SIGNET as an ordinary row cannot list the purpose: that row would stop counting. The
   owner says no ledger runs outside tests.

**Rollback.** Before any row is signed for the new purpose: deploy the older build. It starts on the new database and
writes there, and the link check stays (EXECUTED with `ff524bc`). After such a row, an older build reports it, so do not go back.

## Steps

| Step | Decision | What changed |
|---|---|---|
| 1 | 6 | A fourth trigger, `check_ledger_link`: takes the append lock, then refuses a row that does not link to the newest one, has no hash, has a number drawn too early, or comes at another isolation level |
| 2 | 5 | Where SIGNET's registry lists `sentinel-ledger-person`, a human review, a correction, a reviewer struck off and a floor moved hold only under its key, and no other row does. Each purpose turns its keys on its own |
| 3 | 10 | An unknown `FORTRESS_ENV` stops the ledger, the ingress's key check and two jobs. In production so do an unknown `SENTINEL_EPISTEMIC_MODE`, a missing `MIN_VERSION`, and a SIGNET registry with no purpose for people |
| 4 | 5, 6 | What a second attack on steps 1 to 3 found, below |
| 5 | | Documents |

## Found by attacking this change (step 4)

- **A way around step 1** (EXECUTED). The worker's login may make temporary types. One named `text` that keeps 63 characters cut the
  newest hash short inside the check, and a row with a link cut the same way was accepted. The function's search path is now
  fixed, and the start checks that it is.
- **Two kinds missing from step 2** (INSPECTED). Leave for data to go out (`contract_approval`) and a broken chain accepted
  (`anchor_reseal`) are a named person's acts that no worker writes. Both are on the list now.
- Tried and refused already: a row with the highest number there is, which would leave none for the next. The login may not state a
  number.

## Tests

New: `Tests/test_ledger_link.py`, `Tests/test_startup_settings.py`, and a section in `Tests/test_signet_connection.py`. Twelve
safeguards were taken out one at a time, and a test failed each time.

Tests from before that were edited (rule 6). None was removed, and what each asserts about readers and checkers is unchanged.

| Test | Step | Edit |
|---|---|---|
| `test_counted_rows.py` (5), `test_signed_evidence.py` (3), `test_signed_bindings.py` (1), `test_signet_connection.py` (1) | 1 | They plant a row out of place. The link check refuses it now, so it is planted with that one trigger off (`before_the_link_check` in `conftest.py`), or given a right link where the link was not the point |
| `test_episode_uniqueness_race.py` (helper of 2) | 1 | The row it adds by hand has a right link |
| `test_ledger_locks.py` (1) | 1 | Knows that the fourth trigger fires on insert |
| `test_ledger_anchor_required_in_production.py`, `test_api_key_production_refusal.py` | 3 | `Production` and `production ` are gone from the names that count as "not production": they stop the start now |

Run on step 4 (`0d33270`), locally: 3,290 passed, none failed, none skipped. BISG apart: 16 passed, 6 skipped (they ask the Census
Bureau's servers, which this machine cannot reach). Ruff and bandit clean.

## What this does not do

- A worker that was taken over still has any false **decision** signed. A web entrance that was taken over still forges an approval.
- Worker and ingress under one account get nothing from step 2, and nothing here can see that they share one. `docker-compose.yml`
  sets up neither SIGNET nor signing at the ingress.
- Taking a regulatory lens out is recorded by the program that holds it, so it stays under the worker's purpose, although the row
  names a person.
- The worker's login can still hold the append lock, which stops writing, and add rows whose own hash is false, which every check
  reports for good.
- `sage_k` reads `FORTRESS_ENV` by itself and still takes a misspelt name for "not production".
- An unset `FORTRESS_ENV` is still "not production", and an unset `SENTINEL_EPISTEMIC_MODE` still means `record`. That the
  `MIN_VERSION` given is the newest is not checked.
- Nobody outside the project has reviewed this.
