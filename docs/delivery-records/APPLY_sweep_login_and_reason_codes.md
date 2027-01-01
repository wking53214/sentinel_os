# The cohort sweep without the owner login, and two more empty denial reasons

Date: 2027-01-01. Requested by the owner, as two open items from the closeout of the trust-boundary work.
Starting commit: `main` @ `bc32cf4`.

## What changed

| Step | Change |
|---|---|
| 1 | In the Reg B reason screen, text with no letters ("9", which is HMDA's code for "Other"), one letter repeated, and keys typed in a row ("asdf") are placeholder reasons. Only the lens label moves, 1.0.3 to 1.0.4. |
| 2 | `obligation_sweep.py` and the sealed demographic channel no longer hold the database owner's login. `scripts/bootstrap_ledger.py` makes the table and `sealed_channel_writer` when `SEALED_CHANNEL_RUNTIME_PASSWORD` is set, and records what it changed. |
| 3 | Documents and this record. |

Step 2 in detail. In production the channel refuses the owner's login, whether passed or only present in the environment, and
the sweep refuses a ledger login that could write. Everywhere, opening the channel refuses an account that can do more than add
and read estimates, a database where the table is missing, and a table whose append-only triggers are off. The bootstrap refuses
the ledger writer's account or a shared password here, before it changes any password. Outside production a caller that passes the
owner's login still sets the table up in-process, as the ledger does; the existing tests rely on it.

## Pre-existing tests edited (rule 6)

`test_cassette_version_labels.py`, step 1: the lens label and its code hash, nothing else.

## Tested

- Step 1: 21 reasons, 12 that should be flagged and 9 real ones that should not. In the public 2024 HMDA data for Franklin
  County, Ohio, "Other" is still the only recorded reason that matches a placeholder pattern.
- Step 2: 21 tests in `test_sealed_channel_login.py`, on databases of their own. The channel and the sweep's real command run in
  production on restricted logins only; nine attacks with what the job holds are refused (change, erase or unlock estimates,
  reach the ledger, gain rights); drifted accounts and tables are refused; a second bootstrap changes nothing and keeps the
  estimates; a wrong account name does not reset the ledger writer's password. In the sweep's test the twin is a stub.
- The whole suite at step 2, in parts: 2859 passed, 0 failed, with the 12 tests of
  `test_precedent_transparency_first_light.py` still running when this was written; the pull request's own run covers them. The
  separate BISG run: 16 passed, 6 skipped (they need a Census key).
- ruff and bandit are clean. The container test runs on GitHub only.

## Deploying and rolling back

Nothing changes for a deployment that does not run the sweep, apart from the new lens label, which a worker binds at its first
start. One that does: "Upgrading a cohort sweep that used the owner password" in `DEPLOYMENT.md`. No stored row changes.

## Not covered

- Whoever holds the sweep's account can still add false estimates: the rows are append-only, not signed.
- The bootstrap remakes the table's triggers at each run, so it repairs an altered one without saying it was altered, except in
  the record's added and removed lists. On the ledger's own table it refuses instead.
- `loan_results.py` and `obligation_supersession.py` also take a `--ledger-dsn`. Give them the read-only account; they do not
  check.
- The reason screen still works from patterns. Other nonsense ("flurb") passes, and a flag is a prompt for a person, not a finding.
- The checks here were run by the same agent that wrote the change.
