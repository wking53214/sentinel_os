# Delivery record: CI skip guard, BISG tests in CI, no sudo -E (2026-12-21)

Branch: claude/circuit-validation-benchmark-8nelby, from `main` @ `00d4fd2`.

Source: audit entries P4-30 and P4-31 (re-checked against `main` @ `00d4fd2` and the
`test` job log of that commit before any change). That log printed
`sudo: preserving the entire environment is not supported, '-E' is ignored` twice and
ended `2364 passed, 22 skipped`, all 22 skips in the two BISG test files.

## Steps

1. Step 1: `.github/workflows/tests.yml`. Both pytest lines in the `test` job
   (`Run test suite`, `Summarize results`) drop `-E` from `sudo -E env "PATH=$PATH"`. The
   runner's sudo ignored it, so a job or step variable meant for pytest never reached it.
   No variable was being relied on; PATH was already passed by name. A comment says any
   variable pytest needs must be passed by name on the line. Same pattern as GSA-815 #71.
2. Step 2: `.github/workflows/tests.yml`, `README.md`. A new `Run BISG tests (research
   mode on)` step runs `Tests/test_bisg_estimator.py` and
   `Tests/test_bisg_estimator_live.py` with `SENTINEL_BISG_RESEARCH_MODE=true`. The
   variable is set for those two files only, because it also makes `obligation_sweep.py`
   build a live Census geocoder by default, which would change other tests. The main run
   and the summary step `--ignore` the two files, so each test runs in exactly one place.
   The README row for `bisg_estimator.py` said CI runs none of the BISG tests; it now
   says which run and which still skip.
3. Step 3: `sentinel_os/conftest.py`, new `sentinel_os/Tests/test_skip_guard.py`,
   `.github/workflows/tests.yml` (comment only). A skip guard modelled on CNS's
   `conftest.py`: any test that skips (`pytest.skip()`, `skip`, `skipif`,
   `importorskip`) or XPASSes is listed and a green session exits 1. XFAIL is listed,
   not fatal. It is registered as a plugin in `pytest_configure` so it also sees
   `../tools`, which is outside the conftest's directory. The one exception is
   `SKIP_ALLOWLIST`: six entries, one per test in `test_bisg_estimator_live.py`, each
   allowed only with the skip reason `CENSUS_API_KEY not set, or Census geocoding/ACS
   services unreachable`, because those tests need a Census API key and the live Census
   services, which CI does not have. The same test skipping for another reason fails.
   No pattern or file-wide entry. `Tests/test_skip_guard.py` runs the real conftest as a
   plugin against throwaway test files: clean exits 0; a skip, a skipif and an XPASS
   each exit 1; an allowlisted test with its listed reason exits 0, with another reason
   exits 1; the allowlist holds exactly those six. Its five probe skip and xfail lines
   are text written to the child's test file, but `Tests/test_repository_ratchets.py`
   reads every skip-shaped line, so they are recorded as five new rows in
   `Tests/fixtures/repository_ratchet_baseline.json`. That baseline says adding a row is
   a reviewed decision: these five are for review in this pull request.
4. Step 4: this delivery record and its line in the index.

## Skips before and after

| | Before (`00d4fd2`) | After |
|---|---|---|
| Main run (`. ../tools`) | 2364 passed, 22 skipped (all BISG) | 2371 tests: the 22 BISG tests run in their own step instead, 7 guard tests added; 0 skipped |
| BISG step | did not exist | 16 passed (`test_bisg_estimator.py`), 6 skipped (all on the allowlist) |
| A skip not on the allowlist | reported green | fails the run |

## Tests

- Pre-existing tests edited: none. Pre-existing fixture edited: the five appended rows
  in `Tests/fixtures/repository_ratchet_baseline.json` (step 3). No existing row changed.
- Run locally (Python 3.13, native PostgreSQL 16, redis-server on 6379, the twin
  identities provisioned with `scripts/twin_ensure_services.sh`):
  - `main` @ `00d4fd2`: 2352 passed, 12 failed, 22 skipped. The 12 were all in
    `Tests/test_twin_live.py`, each `Permission denied` on the interpreter of a
    virtualenv in a root-only directory that the twin service users could not read: a
    local setup fault, not code. CI passes them on `main`.
  - After step 3, the main run as CI runs it: 2370 passed, 1 failed, 0 skipped (the
    twin tests passed this time). The failure was `test_no_new_skip_sites`, caused by
    step 3's probe lines; fixed in step 3 by the baseline rows above, after which that
    test, `Tests/test_skip_guard.py` and `Tests/test_container_ci_job_present.py` pass.
  - The BISG step as CI runs it: 16 passed, 6 skipped, all six on the allowlist, exit 0.
- `ruff check .` and `bandit -r . -c bandit.yaml`: clean. `python3 tools/doc_freshness.py`:
  FRESH (no file `COMPLIANCE.md` names was changed; it names no workflow, and
  `conftest.py` and test files are excluded from its claim set).

## Not changed

- No source file outside test configuration, no ledger column, hash or key.
- The six live BISG tests still do not run in CI. Running them needs a `CENSUS_API_KEY`
  secret and a decision that CI may call the live Census services; that is the owner's.
- A local run without Postgres, Redis or the twin identities now exits 1 on the skips
  those tests take, by design. The guard names each one.
