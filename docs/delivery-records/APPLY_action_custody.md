# Delivery record: custody of actions decided by an action gate

Branch `feat/action-custody-intake`, from `main` @ `70b4b3f`. Requested by the owner. The other half is `custody_handoff.py` in observe-perceive, branch `feat/custody-handoff`.
Goal: observe-perceive's settled decisions reach this ledger, one way, so a rewrite of its own log shows, and each ruling is held against what happened. The contract is
[`../action_custody_v1.md`](../action_custody_v1.md).

## Steps

| Step | Change |
|---|---|
| 1 | `cassettes/governed_action_cassette.py` and its lens `regulatory_cassettes/action_custody.py`, listed in `LENSES`. They name each other, so they are one step. |
| 2 | `tools/compare_action_log.py`. |
| 3 | `sentinel_worker.py` refuses to start a cassette that needs every case recorded without a lens that does it; `docker-compose.yml` passes `SENTINEL_CASSETTE`, default `mortgage`. Tests for steps 1 to 3. |
| 4 | Documents, `COMPLIANCE.md` re-stamped for this change only, this note. |

Why a lens and not a harness change: the harness writes a row only for a case that goes to the governor, unless a live lens asks for every case. Using that existing switch leaves
`governance_harness.py` alone, so no other cassette's code hash or label moved.

## Pre-existing tests edited (rule 6)

`Tests/test_cassette_version_labels.py`, step 1: two new lines in its tables, and the lens test reads both shipped lenses. No recorded hash changed.

## Tested

- New: `Tests/test_governed_action_custody.py`, 33 tests, on cases built by the real sender. Twelve deliberate faults were put in one at a time; eleven failed a test, and the twelfth does since a case was added for it.
- The whole suite on this branch, in parts against PostgreSQL 16 on Python 3.12: no failures. `Tests/test_precedent_transparency_first_light.py` (12) was run by itself. The six live Census tests were not run. ruff and bandit clean.
- End to end: the real ingress and worker, `FORTRESS_ENV=production`, its own database and queue, fed by observe-perceive's real orchestrator and sender. Seven situations, each recorded with the right answer. Then: worker
  killed, queue wiped with jobs in it, everything sent again, wrong API key. Nine decisions sent, nine rows, `verify_receipts.py` VERIFIED. Then the log was rewritten and re-signed with its own key: it verifies by itself, and both sides named the change.
  This run was by hand and is not in CI.

## Not touched

No ledger column, hashed field or key. No other cassette. No change to the governor.

## Not verified

- No independent reviewer has looked at it, and nothing runs it in production.
- The compose file was not started with this rule pack.
- The sender writes the `verified` stamp. Nothing here can tell an independent effect log from one the gate wrote.
- A case that disagrees is recorded as not approved with the governor's reason (for example "No API client configured"). The finding itself is in the case's `effect_log_checked` event, one row away.
