# Delivery record: the writer without the owner's login

From `main` @ `d47911b44cb55049b3d65b037c9ed8cb689ac31e`. Date: January 1, 2027. Step 1 of
`docs/architecture/OUTSTANDING_SEPARATE_SIGNER_v1.md`. The last code commit is step 5; step 6 is documents.

The worker held the database owner's password, which in the shipped compose file is a superuser. Every time it opened the
ledger it used that login to create the table, install the append-only triggers, set the restricted account's password
and check the anchor. Whoever took the worker over could switch the triggers off, rewrite history, and sign and seal the
result with the key it also held.

Now a person runs `scripts/bootstrap_ledger.py` once with the owner login, and it ends. The worker holds the restricted
account only. If the database is not ready it stops and says so. It cannot fix it.

**The signing key and the anchor are still in the writer.** This takes away one of the three things it held.

## Before you upgrade

Follow "Upgrading a deployment whose worker held the owner password" in `sentinel_os/DEPLOYMENT.md`. In short:

- **Run the bootstrap before the new worker starts.** Without it the worker stops and names the command.
- **Images built earlier may contain your secrets.** Docker copied `.env` into the image, for the worker and the ingress.
  Delete those images and replace what was in the file.
- **Change the owner password inside PostgreSQL,** and read the bootstrap's `review` list. The old worker held that login,
  and whatever an intruder planted with it would outlive this upgrade.
- **Going back** works: nothing in the database was removed or renamed. The old version needs the owner password in the
  worker again. Steps are in the same section.

## Steps

| Step | Files | What changed, and why |
|---|---|---|
| 1 | `governance/ledger_locks.py` | The proof that an account is restricted now also covers copying the server, its files and programs, and creating objects in the ledger's schema. The last one is a way up to the owner on PostgreSQL 14 and older: an operator planted there runs as whoever queries the ledger next. |
| 2 | `governance/ledger_postgres.py`, `scripts/bootstrap_ledger.py` | Provisioning is its own operation. Opening the ledger without an owner login does none of it and proves it was done. With `FORTRESS_ENV=production`, an owner login is refused, used or only present. |
| 3 | `sentinel_worker.py`, `human_review_ledger.py`, `twin_shipper.py`, `scripts/verify_ledger.py`, `export_ledger.py`, the `record_*` commands, `accept_and_reseal_anchor.py`, `ledger_backup_verify.sh` | Everything that opened the ledger as the owner opens it as the restricted account. |
| 4 | `docker-compose.yml`, `Dockerfile`, `.env.example`, `scripts/check_compose_boundary.sh`, `.github/workflows/tests.yml` | A one-shot `ledger-bootstrap` service that plain `up` does not start. The worker has no owner variable. CI starts the real containers and attacks them from inside the worker. The image creates the anchor directory for its own user: before this, the shipped worker never started. |
| 5 | `.dockerignore`, `ledger_locks.py`, `ledger_postgres.py`, `bootstrap_ledger.py`, `ledger_backup_verify.sh`, the compose check | What three reviews found. Next section. |
| 6 | Documents, and this record | Also the revised signer design and a new review of unsigned rows, `docs/architecture/ATTESTATION_COVERAGE_REVIEW_v1.md`. |

`git diff --stat d47911b..HEAD` has every file.

## What the reviews found

Three reviewers worked separately on steps 1 to 4: the code, an attacker holding the writer, and the architecture. They
did not agree, and the evidence settled it. The attacker's review said the separation holds, having tested only SQL. The
other two found the owner password inside the image. They were right, and step 4 alone would have failed its own purpose.

| Finding | Outcome |
|---|---|
| `.env`, with the owner password, was copied into the image | Fixed. The compose check failed on the old file and passes on the new one |
| On an empty database, bootstrap gave a privileged account the worker's password, then refused | Fixed, tested |
| An audit refused older or open ledgers that it used to check | Fixed, tested. An open schema is now a finding of the audit |
| Owning the database, or creating schemas in it, was not seen as a privilege | Fixed, tested |
| The owner password passed as `PGPASSWORD`, or under another account's name | Refused in production, tested |
| What an intruder planted before the upgrade survives it | Bootstrap lists it. A person must judge it |
| The backup script held the owner login and the signing key together, and hid why a restore was refused | The programs that use the owner login no longer get the key. The script itself still needs both |
| A lost `id` default, row level security, or a look-alike index passed as ready | Fixed, tested |
| Bootstraps of two databases on one server could collide | Retried |
| A process with the restricted login can hold a lock that stops every writer, for as long as it likes | Open. Below |
| `FORTRESS_ENV` is matched exactly: `Production` is not production | Open, as everywhere in this repository. Compose and the image set it correctly |

## Pre-existing tests edited (rule 6)

| Test | Step | Why |
|---|---|---|
| `Tests/test_ledger_anchor_required_in_production.py` | 2 | Opened a production ledger with the owner login. Provisions first, then opens without it |
| `test_the_command_has_no_default_credentials` in `Tests/test_floor_policy.py` and `Tests/test_reviewer_revocation.py` | 3 | The password the command needs is now the restricted account's |
| `test_queue_identity_converter.py`, `test_multi_worker_breakers.py` | 3 | The worker they start no longer sets the database up, so the test does |
| `tools/wiring_verify/tests/test_acceptance.py::test_deployed_entry_points_match_compose_services` | 4 | Compose has one more program |

## Tested

- **The suite, on the code of step 5,** in parts with a database and a Redis each, `tools/` and the live twin included:
  2670 passed, 0 failed. The separate BISG run: 16 passed, 6 skipped (Census key). Nothing else was skipped.
- **`Tests/test_runtime_only_writer.py`** (new, 84 tests): the privilege attacks, a first, repeated and damaged
  bootstrap, and each refusal by name.
- **`scripts/check_compose_boundary.sh`,** on the real containers: the worker refuses before the bootstrap; the bootstrap
  runs twice and changes nothing the second time; the worker starts with the restricted login; 17 attacks from inside it
  are refused by PostgreSQL for lack of privilege; no value it holds opens the owner account; no file in it holds the
  owner password; the chain verifies after a restart. Here it used a stand-in base image, because this network cannot
  reach the Debian mirror. CI uses the real one.
- **Against `main`:** the shipped worker stops at every start, and with an open schema the restricted account made itself
  a superuser through one owner query.
- 40 bootstraps over four databases on one server at once: no failure.
- ruff, bandit, pip-audit, gitleaks and the document freshness check pass.

## Shown, and not shown

**Shown,** by attacks run with everything the worker holds: it cannot change, delete or truncate a row, switch a trigger
off or replace its function, change any account but its own password, become the owner, create objects, or read the
server's files. Without the bootstrap it does not start. Running the bootstrap twice changes nothing.

**Not shown:**

- Any protection from the database owner, or from whoever administers the host or Docker on it. There is none.
- Anything about a production deployment. This ran on PostgreSQL 15 in the compose containers and 16 in the test
  databases.
- A real streaming standby, PostgreSQL 14 or older, or a managed database service. The older default was imitated on 16.

## Limits that remain

- **The writer still holds the signing key and the anchor.** Whoever takes it over can add false rows that verify. With
  the owner login from somewhere else as well, they can rewrite history and re-seal it, and only the twin shows it.
- **The writer can stop the ledger.** It can add a row that does not verify and cannot be removed, change its own
  password, or hold the lock every writer waits for. Bootstrap resets the password,
  which stops new logins and not a session that is already open: the owner must end that one (`pg_terminate_backend`).
- **The host holds both.** `.env` has the owner password next to the signing key, and `docker inspect` shows the owner
  password on the database container.
- `obligation_sweep.py` and `sealed_demographic_channel.py` still use the owner login, for another table. They are a
  separate job, not the writer, and not in the compose file.
- Outside production, a program that passes the owner login still sets the database up in-process. The tests and GSA-815
  rely on it.
- **GSA-815** (at `af4e111`) uses this repository as a submodule pinned to exactly `d47911b`, so nothing reaches it until
  that pin moves. Its tests were run with both versions: 404 passed and the same 3 failed each time, all three needing
  the live Anthropic API. It passes the owner login in `governed_pipeline.py` and `recommendation_impact.py` and never
  sets `FORTRESS_ENV`, so it keeps working and **gains nothing** until it adopts the bootstrap. Its `iceberg/` job was not
  run. Its deployment was not checked.
