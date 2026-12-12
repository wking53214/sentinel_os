# Delivery record: outsider-ready front page

Branch: fix/outsider-ready-front-page (from `main` at `f007632`)

## Why

The 2026-12-11 scorecard of this repository failed two of four launch-gate items for asking strangers to look at it: no
five-minute try at the top of the README, and no statement that the repository is built with heavy AI assistance (it showed only
in commit history). It also found three scripts that point at a service and a compose file this repository does not have.

## Steps

1. Step 1 (`aa2465c`): `README.md` gains, above the Contents line, a status line, a "Try it in five minutes" section and a
   "How this was built (AI assistance)" section; the Contents line gains both. The try section runs the standalone fair
   lending test (`fair_lending_test.py`) on the 10,000 synthetic mortgage rows and verifies the report. No database, Redis or
   network is needed after the install. New `Tests/test_readme_try_it.py` runs the section's two commands in a temporary
   folder and checks that the printed results match the prose.
2. Step 2 (`f55cc0d`): `sentinel_os/start_production.sh`, `sentinel_os/smoke_test.sh` and `sentinel_os/load_test_live.py` are
   removed and copied unchanged to the Graveyard repository (`sentinel_os/2026-12-11-stranded-ivr-lane-scripts/`, with a
   BURIAL.md). `CONTRIBUTING.md` no longer sends contributors to `load_test_live.py`.
3. Step 3: this record and a changelog entry.

## What the three scripts were

They are not abandoned. They drive the IVR lane (health, metrics, `/process` and `/batch` on port 9090) and its production
compose file, which moved to GSA-815 on 2026-08-28. GSA-815's root holds `docker-compose-prod.yml` and
`api_server_resilient.py` (INSPECTED 2026-12-11 at GSA-815 `14861a1`), and has no start, smoke or load script of its own. They
could not be run here (no Docker in the session), so they were not ported. The BURIAL.md says how to revive them in GSA-815.

## Pre-existing tests edited

None. Two new cases in `Tests/test_readme_try_it.py`.

## Found while doing this

- `fair_lending_test.py --verify` on an unsigned report exits with code 2 ("intact but never signed"), not 0. The new test found
  this on its first run, and the README now says so.
- The first run of the demo in a folder succeeds; a second run with the same `--out-prefix` refuses to overwrite. The README says so.
- Issues and Discussions are both enabled on this repository (read from the GitHub API 2026-12-11).

## Not changed

- Sections 1 to 12 of the README, including the test counts and stamps in sections 4 and 8, are as they were.
- `.ghost_baseline.json` still lists findings for `load_test_live.py`. It is a record and nothing reads it.
- `production_config.yaml` stays: `sentinel_os/__init__.py` names it as the source of the system version.
- No code changed. The AI-assist wording (531 of 829 commits carry a Claude author, co-author or session line, counted from
  `git log` at `f007632`) is a statement of fact about history plus a description of how direction and merging work; the owner
  should confirm the wording.

## Verification (2026-12-11, Python 3.13, Postgres 16, Redis)

- Fresh clone, new virtual environment, the README's own commands: install 21 seconds, demo under 1 second, verify exits 2 as documented.
- Full CI command (`python -m pytest . ../tools` from `sentinel_os/`): 2165 passed, 22 skipped, 0 failed (2163 passed before the two new cases).
- `ruff check .`: clean. `bandit -r . -c bandit.yaml`: exit 0. `tools/doc_freshness.py`: FRESH.
- Breaking the README's stated result on purpose fails the new test; restored, it passes.
