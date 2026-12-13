# Delivery record: history sweep round 3 (sentinel_os)

Branch `claude/history-sweep-round-3-xvbl9w`. Step 1 (the integrity-response runbook section, `fae58ad`) merged in sentinel_os #163 (`fd3607e`). Steps 2 to 9 are built on `main` @ `fd3607e`.

## Steps
2. `ca192f0` (A, empty ledger passes as OK). `governance/ledger_postgres.py` `verify_chain` returned `ok` with 0 entries before it read the head anchor. When the anchor file at `ICEBERG_LEDGER_ANCHOR_PATH` exists, an empty table now goes through the same anchor check as any chain: an anchor that sealed rows gives `Chain: TRUNCATED (the chain holds 0 row(s) but the anchor sealed N; N row(s) are missing from the tail)`, the detail `tools/verify_receipts.py` prints as `TRUNCATED row=- ...` for an empty export. An unreadable or untrusted anchor over an empty table is TRUNCATED too, as it already was over a chain with rows. Unchanged: no anchor configured, a configured location with no anchor file yet (a ledger never appended to), and an anchor that sealed 0 entries. Runbook 12.1 and 12.7 item 10, and `AUDIT_PLAYBOOK.md` H5, updated.
3. `cb0e4f9` (B, ledger S45-028). `sage_k/kernel.py` `audit_append` swallowed `IOError`. It now raises `RuntimeError("Audit Exception: could not write audit record <event> to <path>: ...")`, chained from the `OSError`, and a `run_cycle` that cannot record a step stops there. Raising rather than counting and warning matches the module's fail-closed conventions: production refuses a missing or published key at import with `RuntimeError`, and `IntegrityLayer` raises on NaN input. `DEPLOYMENT.md` updated.
4. `ee64f0f` (C, ledger S15-033). `api_key_auth.py`: with `ICEBERG_API_KEYS` unset and `FORTRESS_ENV` exactly `production` (the switch `sage_k/kernel.py` and `sage_k/gsa_adapter.py` read), `APIKeyManager` raises instead of generating and printing a development key, so `api_key_auth` and the ingress that imports it at module level (`api_server_v2.py`) refuse to start. Outside production nothing changes. `DEPLOYMENT.md` and the root `README.md` failure-behaviour line updated.
5. `414a0de` (D) IVR cassette without `rl`, version 2.0.6.
6. `f545752` (D) banking cassette without `rl`, version 2.0.5.
7. `543c546` (D) `cassette_capabilities.py` without `rl`.
8. `1198880` (D) `cassettes/README.md` and `APPLY_remove_rl_capability.md`, which records steps 5 to 7 in full.
9. This note and the `COMPLIANCE.md` Last Updated line and stamp (`main` @ `fd3607e`).

## Tests added (each fails on the code before its step; checked by running it against the old file)
- Step 2: `Tests/test_empty_ledger_anchor.py` (6 tests, no database: a ledger built without `__init__` over a pool that returns no rows; 3 fail on the old code, the 3 that pin unchanged behaviour pass on both), and `test_e_an_emptied_ledger_is_truncated_under_its_anchor` in `Tests/test_verdict_receipts.py` (live database; fails on the old code).
- Step 3: `sage_k/Tests/test_audit_write_failure.py` (4 tests, fresh interpreter each; 3 fail on the old code, the writable-log case passes on both).
- Step 4: `Tests/test_api_key_production_refusal.py` (9 tests, fresh interpreter each; the 3 production-refusal cases fail on the old code, the 6 unchanged-behaviour cases pass on both).
- Steps 5 to 7: `Tests/test_rl_out_of_kernel.py` (6 tests, 2 per step, each pair failing on the code before its step).

## Existing tests edited (rule 6)
- `Tests/test_cassette_snapshot_forensics.py` (step 5): the IVR snapshot capability list drops `"rl"`.
- `Tests/test_capability_gate.py` (step 6): banking is asked for routing and self-healing instead of routing, rl and self-healing; docstring and unused import follow.
- `Tests/test_gsa815_contract.py` (step 7): `CAPABILITY_RL` and `ReinforcementLearning` removed from the `cassette_capabilities` symbol list.

Steps 2 to 4 edited no existing test. Step 2 added one new test function to `Tests/test_verdict_receipts.py` and changed nothing else in it.

## Verification (local, Python 3.13 venv, native PostgreSQL 16 and redis started in the sandbox, run as root, `scripts/twin_ensure_services.sh` provisioned)
- Baseline, `main` @ `fd3607e`, `pytest . ../tools` from `sentinel_os/`: 1549 passed, 8 failed, 22 skipped. All 8 failures were `test_twin_live.py` services that never became healthy (the receiver, run as another OS user, failed inside anyio with `KeyError: 'asyncio'`); environmental, not code.
- After step 2, full suite: 1550 passed, 14 failed (all `test_twin_live.py`, same cause), 22 skipped.
- Steps 3 to 7: the affected suites (`sage_k/`; the API and contract suites; every test file that loads a cassette or the capability registry, 40 files at step 7) all passed.
- Final code (step 8 head), full suite: 1581 passed, 0 failed, 22 skipped. `test_twin_live.py` passed in full on this run, so its earlier failures were the sandbox, not this branch. The count is the baseline's 1579 collected plus 26 new tests, less the 2 contract-list cases removed in step 7.
- The 22 skips are BISG tests that need `SENTINEL_BISG_RESEARCH_MODE` or a Census API key; they skip on `main` too.
- `ruff==0.15.22 check .`: all checks passed. `bandit==1.9.4 -r . -c bandit.yaml`: no issues. `python3 ../tools/doc_freshness.py`: FRESH after step 9 (STALE at step 8, as expected, because steps 2 and 5 changed `governance/ledger_postgres.py` and `cassettes/ivr_cassette.py`, which `COMPLIANCE.md` names).
- Not run: the CI runner itself (Python 3.12, its own Postgres and redis service).

## Known limits
- A full wipe is caught only through the anchor. With no anchor configured, or with the anchor file deleted along with the rows, an empty table still verifies as OK; `verify_chain` cannot tell that from a ledger that never received traffic.
