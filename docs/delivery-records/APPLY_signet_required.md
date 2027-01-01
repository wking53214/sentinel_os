# Delivery record: production signs through SIGNET and no other way

On `main` @ `2982b27`. Date: January 1, 2027. The owner's decision number 1 in section 4 of
[`PRODUCTION_READINESS.md`](../assurance/PRODUCTION_READINESS.md).

**What it changes.** With the shared key, whoever can check a signature can make one, and the writer held it. With
`FORTRESS_ENV=production` a ledger that writes now refuses to start unless it signs through SIGNET, a separate program under
another account. Nothing changes outside production.

**What it does not change.** SIGNET signs what it is asked to. A worker that was taken over can still have a false ordinary row
signed. That row is then in SIGNET's log too, where the worker cannot remove it.

## Before you upgrade

The owner says no ledger runs outside tests. For one that does:

1. Everyone who checks the ledger upgrades first, if it was signed with a shared key until now. Moving to SIGNET is one way.
2. With the compose file: `signet-setup` once, its two settings into `.env`, the root key offline, `ledger-bootstrap`, then `up`.
   `ICEBERG_LEDGER_ATTESTATION_KEY` is not read there any more. To check rows it signed, put it in
   `ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS`.
3. An older `ledger_anchor` volume is closed to the `operator` account. `DEPLOYMENT.md` has the one command that opens it.
4. Anywhere else: SIGNET and the writer must be two accounts, or the writer does not start.
5. Rebuild the image. The application's files in it belong to root now, so nothing may write into `/app`.

**Rollback.** Before the first row SIGNET signed: deploy the older build with the shared key. After it, an older build that
knows SIGNET still works, set up for SIGNET. Going back to the shared key does not: each such row is `UNATTESTED`.

## Steps

| Step | What changed |
|---|---|
| 1 | `scripts/setup_signet.py` makes the keys, a config with SIGNET's production limits and the signed registry, and moves the root key out. SIGNET's pin moves to `24bde90`, which adds only the comparison of its log with a ledger |
| 2 | The refusal. The setup command for the database refuses to hold SIGNET's socket. The compose file runs SIGNET, and the worker there has no key. Commands that record a person's act have an account of their own |
| 3 | What a separate reviewer found in steps 1 and 2, below |
| 4 | Documents |

## Found by a separate reviewer (step 3)

A second AI attacked steps 1 and 2. It found no setting that starts a production writer on a shared key. It found eight gaps.
All are closed, and each has a test or a step in the container check, except where the last column says otherwise.

| Found | Now |
|---|---|
| A production writer started with SIGNET under the writer's own account, where it can open SIGNET's keys | Refused |
| On an upgrade the anchor's old volume is closed to people's commands | One documented command, run by hand once on such a volume. No automatic test |
| After a lost registry, following the setup command's own advice wrote version 1 again and forgot a revoked key | It writes a first registry only where nothing was signed |
| The setup command said "ready" with keys missing, for other accounts, or with a registry nobody could read | It checks each of these first |
| A name too long, or a stop while a key was being written, could not be finished by running it again | Both can |
| The backup check failed where SIGNET's socket was set | It takes the socket away from the owner's part |
| A worker that was taken over could rewrite the commands a person runs in its container | The files belong to root. The guide says `run` and never `exec` |
| Starting before the setup gave a message that did not say what to do | It names the command |

## Older tests changed

Each starts a production writer, or asks for a production signer. None asserts anything else than before.

| Test | Step | Change |
|---|---|---|
| `test_ledger_anchor_required_in_production.py::test_production_with_an_anchor_starts_and_anchors_its_head` | 2 | Signs through a running SIGNET |
| `test_runtime_only_writer.py::test_a_writer_starts_and_works_with_the_runtime_account_only` | 2 | The same |
| `test_runtime_only_writer.py::test_production_refuses_the_owner_login_used_or_only_held` | 2 | The same |
| `test_signet_connection.py::test_production_needs_the_purpose_for_people` | 3 | SIGNET counts as another account |

## Evidence

EXECUTED on January 1, 2027, on the branch:

- The full suite, `sentinel_os/` and `tools/`: 3,342 passed, none failed. The separate BISG run: 16 passed, 6 skipped because
  they need the Census Bureau's servers. Ruff and Bandit clean.
- `scripts/check_compose_boundary.sh` in real containers, with a stand-in for the base image: the setup twice, the root key
  copied out and removed, and then from inside the worker: no key, no way to change the registry, the socket or the code, a
  person's signature refused, a shared key refused. With SIGNET stopped nothing was written; started again, the same command
  worked.
- The daily commands in `DEPLOYMENT.md`, as written there: SIGNET's log and the ledger matched, 6 of 6 ordinary rows and 2 of 2
  for what a person did.
- Each new safeguard taken out on purpose, 23 in all: a test failed each time.

**Not shown.** SIGNET on a machine of its own. SIGNET and the writer as two accounts in the unit tests, which have one account
and pretend the other: the container check has both. Changing or revoking a key in the container setup: described, not run. A
long run, real volume, or a review by a person outside the project. GSA-815 is pinned to an older version and does not have
this; when it moves, its production needs SIGNET as well.

**Known limits.** A writer that runs as the system administrator can open any file on its machine, SIGNET's keys included, and is
not refused. In the compose file the worker is not the administrator. The web entrance still records no human review there.
