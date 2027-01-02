# Delivery record: production records only cases their source signed

On `main` @ `43958b2`. Date: January 2, 2027. The owner's decision number 11 in section 4 of
[`PRODUCTION_READINESS.md`](../assurance/PRODUCTION_READINESS.md), made when asked whether production should refuse to run without it.

**What it changes.** The source floor was off until a person turned it on. A production ledger where nobody did looked healthy, and
a worker that was taken over could record a case nobody submitted, with every check passing. With `FORTRESS_ENV=production`:

- The worker does not start until a person's signed row requires a source's signature on every case. It says which command does it.
- The ledger refuses every decision until then, signed case or not, whichever program asks.
- That requirement cannot be taken down there. Taken down from a program outside the production profile, it stops production.

Nothing changes outside production. No row format, hash or checker changed.

**What it does not change.**

- A source can sign a false case. The signature shows who said it, not that it is true.
- A worker that was taken over does not obey its own start check. It still cannot turn the floor on or off, since SIGNET gives the
  worker's account no person's signature, and from the floor row on every checker names an unsigned decision. **Before** that row no
  checker objects to one. So look at the ledger when you record the floor: a new one should hold no decision yet.
- Nobody goes live before the system their cases come from can sign. No real system does yet.

## Before you upgrade

The owner says no ledger runs outside tests. For one that does, in this order:

1. Every checker first, if it is older than `APPLY_evidence_trust.md`.
2. Register the source, and raise `ICEBERG_LEDGER_SIGNET_MIN_VERSION` to the version printed.
3. Have the source sign what it submits. Jobs already waiting in the queue without a signature will be refused: let them finish first.
4. A person records the floor. Then start the new worker.

**Rollback.** The older build works on the same ledger. The floor stays on, and it refuses unsigned cases as well.

## Steps

| Step | What changed |
|---|---|
| 1 | The rule, in `governance/ledger_postgres.py` and `sentinel_worker.py`, with its tests. The three container checks register a source and have a person require its signature before they start the worker |
| 2 | Documents. The start instructions in `sentinel_os/README.md` were from before SIGNET was required and no longer worked; corrected |
| 3 | This record |

No pre-existing test was edited. In the container checks, two queries that counted every floor row now name the floor they mean,
since there is a second one.

## Results

| Check | Result |
|---|---|
| Full suite, both directories | 3,473 passed, 1 failed, 3 errors in eight parallel parts; run again in CI's order, those four pass, so all 3,477 have passed. See below |
| BISG run | 16 passed, 6 skipped (they need the Census site and a key) |
| New tests | 9, in `Tests/test_signed_cases_in_production.py`. Each of the three parts of the rule was taken out in turn, and at least one of them failed each time |
| `check_compose_boundary.sh` | PASS. The worker waited, could not meet its own condition, and started by itself once a person had. A person could not take the requirement down |
| `check_recovery_drills.sh`, `check_separate_signer.sh` | PASS |
| ruff, bandit, documentation freshness | Clean |

**The four that did not pass the first time**, neither caused by this change, and neither test edited:

- `test_require_events.py`, three errors: it expects a table that an earlier test file makes, and here it came first in its part.
  On `43958b2`, run by itself, it gives the same three errors.
- `test_stated_figures.py::test_the_worker_seals_the_check_and_none_of_the_document`: it looks for the digits `3150` anywhere in
  the stored rows, and a random hash contained them. It passed when run again. It can turn a CI run red by chance.

**Not tested.** A signed case going through the queue of the running containers to a recorded decision: that path is tested against
a real database and SIGNET, not in the containers. A real source system. Nobody outside the project has reviewed this, and no
separate reviewer attacked it.
