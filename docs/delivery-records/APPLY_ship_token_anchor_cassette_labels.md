# Delivery record: twin ship token name, production head anchor, kernel cassette labels

Branch `claude/history-sweep-round-3-xvbl9w`, based on `main` @ `2c2546b`. Three owner decisions, one numbered step each, then the COMPLIANCE.md refresh and this note.

## Steps
1. Step 1 (`2b4b8bb`), ledger item S28-044: the twin ship token is read from `SENTINEL_TWIN_SHIP_TOKEN`, then from `SENTINEL_SHIP_TOKEN`.
2. Step 2 (`cbe2502`): under `FORTRESS_ENV=production` the ledger refuses to start without `ICEBERG_LEDGER_ANCHOR_PATH`.
3. Step 3 (`dbdba54`): the three kernel cassettes get new version labels, and a guard test records label and code hash.
4. Step 4 (`80b1405`): COMPLIANCE.md refreshed and restamped (`main` @ `2c2546b`), because step 3 changed files it names.
5. Step 5: this note.

## Step 1: the ship token name
What was wrong: the operations runbook (`docs/pass3/SENTINEL_OS_08_OPERATIONS_RUNBOOK_v3.md`, configuration block) and `docs/architecture/SENTINEL_OS_QUICK_REFERENCE_v1.md` tell operators to set `SENTINEL_TWIN_SHIP_TOKEN`, and `sentinel_worker.py`'s own comments use the `SENTINEL_TWIN_` prefix, but the worker read only `SENTINEL_SHIP_TOKEN`. A twin configured from the runbook stayed off with no message. `obligation_sweep.py` and `obligation_supersession.py` default their `--ship-token` from the same older name. DEPLOYMENT.md and COMPLIANCE.md documented the older name. The receiver keeps each replica's ship token in its database (set at registration) and reads no environment name, so it is unchanged. `.env.example` and the compose files name neither.

Choice: one resolver, `obligation_sweep.ship_token_from_env`, used by all three readers, since they send the same token to the same twin.
- `SENTINEL_TWIN_SHIP_TOKEN` is read first, so the documented name works.
- `SENTINEL_SHIP_TOKEN` is the fallback, so a deployment that set the older name keeps working unchanged.
- Both set to different values raises `RuntimeError` (the two CLIs report it as a usage error). Nothing can tell which one the operator meant, and the wrong one would fail every twin call. The message names both variables and neither value.
- An empty value counts as unset, as the old `and ship_token` check treated it.
- An explicit `--ship-token` is used as given, as before, and the environment is not read.

The resolver lives in `obligation_sweep.py` because the worker already mirrors that CLI's twin client and `regulatory_deck.py` already imports from it. That module is not on the cassette code-hash surface, so no cassette hash moved. The worker refuses on a conflict even when the replica id or receiver URL is unset, which is simpler and still only fires on a misconfiguration.

Docs: DEPLOYMENT.md, COMPLIANCE.md (cohort dimensions entry) and a comment in the runbook's configuration block.

Tests added: `Tests/test_twin_ship_token_name.py` (17). On the old code the file cannot import the resolver, so every test in it fails. The tests cover the resolver itself; the worker activating the twin under each name and refusing two different tokens; and both CLIs reading each name, refusing a conflict, and letting the flag win.

## Step 2: the production head anchor
`PostgreSQLLedger.__init__` raises `RuntimeError("Security Exception: a production profile (FORTRESS_ENV=production) requires ICEBERG_LEDGER_ANCHOR_PATH. ...")` when `FORTRESS_ENV` is exactly `production` and the anchor path is unset or empty. It sits next to the existing attestation-key refusal, before any database connection. The style follows `GsaUniversalAdapter`'s GSA chain key refusal ("Security Exception:") and `api_key_auth`'s use of the same switch. Every entry point that builds the ledger shares it: the worker, `GovernanceHarness`, the ingress review routes, `scripts/verify_ledger.py`, `scripts/record_floor_policy.py`, `scripts/record_reviewer_revocation.py` and `contract_retention.py`. So an audit run with `FORTRESS_ENV=production` set also needs the anchor path. Outside production nothing changes. The existing boot checks on a configured path (it must be writable, and it needs the attestation key) are unchanged.

Docs: DEPLOYMENT.md (`FORTRESS_ENV` and `ICEBERG_LEDGER_ANCHOR_PATH` rows), the runbook's section 12.7 item 10 and its grounding note, TROUBLESHOOTING.md (the anchor section), and the COMPLIANCE.md Known Limitations entry on database-owner tampering. `.env.example` does not list the anchor path. Its `FORTRESS_ENV` comment names only the sage_k refusal (it already omitted the API key refusal), so it was left unchanged. The error message names the variable to set.

Tests added: `Tests/test_ledger_anchor_required_in_production.py` (7). The two refusal cases (unset and empty) fail on the old code, which tries the database and raises `OperationalError`. The production-with-anchor case and four non-production values (unset, `staging`, `Production`, `production ` with a space) pass on both. They show that a production ledger with an anchor starts and anchors its head, and that nothing changed outside production.

Remaining gap: deleting both the rows and the anchor file is still not caught. The anchor file sits on the ledger host, so whoever can remove both is unseen by `verify_chain`. Closing that needs an anchor kept off the host (for example an external timestamp authority or the customer's twin), which this change does not provide.

## Step 3: kernel cassette version labels
Code hash of each kernel cassette when its current label was introduced, against the hash on `main` @ `2c2546b` (first 16 hex shown; computed with each commit's own `cassette_forensics.compute_cassette_code_hash` in a clean worktree):

| Cassette | Label | Introduced | Hash then | Hash on main | Moved by |
|---|---|---|---|---|---|
| `mortgage-v1` | 1.0.1 | `6d041c1` | `3fef3a586d04f14f` | `cce58faa08b8f9ac` | `f37f8c6`, `e1b33d8`, `4357bf3`, `6dfe8c9`, `f83b118`, `3d82d93`, `18a6072`, `543c546` |
| `standard-ivr` | 2.0.6 | `414a0de` (PR #165 step 5) | `e1882ebfbe92bfbf` | `9923673cf72954d4` | `543c546` (PR #165 step 7, rl leaves `cassette_capabilities.py`) |
| `banking-v1` | 2.0.5 | `f545752` (PR #165 step 6) | `a9e429d875fc668c` | `40755e8f70429016` | `543c546` |

All three differed, so all three were bumped. Each commit in the last column touched a hashed file: the cassette itself or a module in `_GOVERNANCE_CODE_MODULES`.
- `mortgage_cassette.py`: 1.0.1 -> 1.0.2. Neither repo has used 1.0.2. The cassette gains the version-comment block the other two already had, including the 1.0.0 -> 1.0.1 history.
- `ivr_cassette.py`: 2.0.6 -> 2.0.9. Labels used under `standard-ivr`: the kernel's 1.0.0, 1.1.0, 2.0.0 to 2.0.3 and 2.0.6; GSA-815's 2.0.2, 2.0.4, 2.0.5 and 2.0.7 in its history. GSA-815's working tree at `/home/user/GSA-815` (branch `claude/history-sweep-round-3-xvbl9w`, uncommitted) also sets its IVR cassette to 2.0.8. So 2.0.7 and 2.0.8 are both skipped.
- `banking_cassette.py`: 2.0.5 -> 2.0.6. Neither repo has used it (GSA-815 has no banking cassette).

Behaviour of all three cassettes is unchanged; only the labels and comments moved. The new hashes (full) are recorded in the guard test.

Guard: `Tests/test_cassette_version_labels.py` (4 tests) records `cassette_version -> cassette_code_hash` for every `*_cassette.py` in `cassettes/`, loaded through `CassetteLoader`. It fails when a hash moves under an unchanged label, or when a cassette's label is not recorded. The message tells the author to bump the label, say why in the version comments, and record the new pair. No similar test existed: `test_rl_out_of_kernel.py` pins labels only, and `test_code_hash_floor.py` tests the ledger's binding refusal, not the cassettes in the repo. A stray comment appended to `cassette_capabilities.py` made it fail with that message (checked, then reverted). `cassettes/README.md` points to it.

Golden or snapshot data: no golden file records a kernel cassette's current label. `Tests/fixtures/ledger_export_pre_receipts.json` holds `standard-ivr` 2.0.2 and 2.0.3 rows from a pre-change export and must keep its bytes. Tests that write `mortgage-v1:1.0.1` or `standard-ivr:2.0.2` into hand-built rows (`test_floor_policy.py`, `test_lens_floor.py`, `test_verdict_receipts.py` and others) do not load the cassette and were left alone.

Other repos: GSA-815 vendors this kernel at `c9e75c3` and has its own `standard-ivr` cassette. It loads its own `cassettes/ivr_cassette.py`, not the kernel's, and nothing found in GSA-815 loads the kernel's mortgage or banking cassette. These label changes therefore reach GSA-815 only when its pin moves. When it does:
- GSA-815's IVR code hash does not move because of this branch. The shared code-hash surface (`_GOVERNANCE_CODE_MODULES` and `cassette_forensics.py`) is byte-identical between `c9e75c3` and this branch's head, and steps 1 to 3 change only the kernel cassettes' own files, which GSA-815's IVR does not hash.
- The one cross-repo effect is label space: the kernel's `standard-ivr` now uses 2.0.9, so GSA-815's next IVR label must skip it too.
- No GSA-815 test that loads the kernel's cassettes by label was found.

Nothing in GSA-815 was edited.

## Pre-existing tests edited (rule 6)
Each asserts the exact label step 3 changes. Only the value changed. Run unedited against the step 3 code, each fails.
- `Tests/test_mortgage_cassette.py::test_config_identity` (step 3): `mortgage:mortgage-v1:1.0.1` -> `1.0.2`.
- `Tests/test_governance_harness.py::test_harness_binds_cassette_on_construction` (step 3): the binding row it selects, `mortgage:mortgage-v1:1.0.1` -> `1.0.2`.
- `Tests/test_rl_out_of_kernel.py::test_ivr_version_label_is_new` (step 3): `2.0.6` -> `2.0.9`.
- `Tests/test_rl_out_of_kernel.py::test_banking_version_label_is_new` (step 3): `2.0.5` -> `2.0.6`.

No test was edited in steps 1, 2 or 4.

## Verification (local, Python 3.13 venv, native PostgreSQL 16 and redis started in the sandbox, run as root)
- Baseline, `main` @ `2c2546b`, `python -m pytest . ../tools` from `sentinel_os/`: 1626 passed, 16 failed, 22 skipped. All 16 failures were `test_twin_live.py` services that never became healthy, because the other OS users those services run as could not reach the venv under a mode-700 temp directory. After the venv was copied to a readable path, `test_twin_live.py` passed 18 of 18 on the same code, so the baseline is 1642 passed, 0 failed, 22 skipped. A separate first baseline run stopped at `test_grafts.py::test_G4c_done_records_expire_at_the_retention_boundary`, a 200 ms Redis TTL margin. It passed on rerun and in every later full run.
- After step 1: the affected suites (`test_twin_ship_token_name.py`, `test_sentinel_worker_regulatory_deck_env.py`, `test_obligation_sweep.py`, `test_obligation_supersession.py`): 73 passed.
- After step 2, full suite: 1666 passed, 0 failed, 22 skipped.
- After step 3, full suite: 1670 passed, 0 failed, 22 skipped.
- Final code (step 4 head), full suite: 1670 passed, 0 failed, 22 skipped. That is 1642 plus 17 (step 1), 7 (step 2) and 4 (step 3). The 22 skips are the baseline's.
- `ruff==0.15.22 check .`: all checks passed. `bandit==1.9.4 -r . -c bandit.yaml`: no issues. `python3 ../tools/doc_freshness.py`: FRESH after step 4. It was STALE after step 3, as expected, because step 3 changed `cassettes/ivr_cassette.py` and `cassettes/mortgage_cassette.py`, which COMPLIANCE.md names.
