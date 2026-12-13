# Delivery record: chain-link test and container build check

Branch: fix/chain-link-test-and-container-build (from `main` at `1ebfc8b`)

## Why

The 2026-12-11 scorecard of this repository found two gaps that no check would catch:

- Mutation M4: disabling the `prev_hash` link comparison in `PostgreSQLLedger.verify_chain` left all 772 related tests green. A
  direct probe (delete a middle ledger row as owner with triggers disabled) returned `ok=True, violations=[]` with the comparison
  off, and "chain broken (prev_hash mismatch)" with it on. Each remaining row still hashes correctly on its own, so the link
  comparison is the only check that sees a gap.
- Nothing in CI built the container. The production-switch fix was proved by reading the Dockerfile as text, not by running the image.

## Steps

1. Step 1 (`460d988`): new `Tests/test_verify_chain_detects_missing_row.py`, 4 cases: an untouched chain is clean; a middle row
   deleted is reported at the row after the gap and only there; the first row deleted is reported at the new first row; the
   default strict mode raises. The deletion is done as the table owner with row triggers disabled and always re-enabled. No ledger
   code changed.
2. Step 2 (`7a2f7a3`): new `container` job in `.github/workflows/tests.yml`, and `Tests/test_container_ci_job_present.py`, which
   fails if the job or its main checks are removed.
3. Step 3: this record, a changelog entry, and one line each in `SECURITY.md` and `CONTRIBUTING.md`.
4. Step 4: `sentinel_os/Dockerfile` installs `git` beside `curl`. The first real run of the container job (on `ccd3da5`) failed
   at the image's requirements step with "Cannot find command 'git'": `requirements.txt` installs Conservation_Kernel, CNS and
   DIT from GitHub, and `python:3.11-slim` has no git. The Dockerfile on `main` is the same, so the image could not be built
   there either; the new job found an existing defect. Owner decision (December 12, 2026, option A): the one-line fix, not a
   multi-stage build. Tradeoff: the final image carries git. Proved only by this pull request's CI; the sandbox that made this
   change could not reach Docker's image registry.
5. Step 5: `sentinel_os/COMPLIANCE.md` dated note for the step 4 change. `COMPLIANCE.md` names `Dockerfile`, so the
   doc-freshness gate (`tools/doc_freshness.py`) failed on step 4 alone; the note re-reads the claims that name it.

## Proof that the new ledger test bites

With the comparison replaced by `if False:`, 3 of the 4 cases fail ("ok" is True, and the strict call does not raise); with the
original code restored all 4 pass. The source file was restored byte for byte (`git diff` empty).

## What the container job checks

1. The built image has `FORTRESS_ENV=production` and no `ICEBERG_ENV`.
2. The image runs as uid 1000.
3. A bare `docker run` (no flags) exits non-zero, names `FORTRESS_ENV=production`, and prints no `icebergkey_` key. A run that
   stays up (exit 124 from `timeout`) counts as a failure.
4. With `ICEBERG_API_KEYS` set, `import api_server_v2` succeeds inside the image, which proves `requirements.txt` installed.

## NOT verified here

The job has not been run end to end. This session had no container engine and no route to any image registry. What was run: the
same refusal and import behaviours outside a container (bare start exits 1 with the expected message; the import prints
IMPORT_OK with a key), and the job's four shell steps against a stand-in `docker` command for one good case and seven bad cases
(each bad case failed with its own message). The first real run will be on this pull request's own CI. If the build step fails
(for example the sibling-repo installs from GitHub), that is the thing to look at first.

## Pre-existing tests edited

None. Six new cases across two new files.
