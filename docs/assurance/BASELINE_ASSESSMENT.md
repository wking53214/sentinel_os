# Baseline assessment, January 1, 2027

Written before any change was made. Labels: **EXECUTED** (run in this review), **INSPECTED** (read in code, config or a
log), **INFERRED**, **UNKNOWN**. Times are UTC.

## 1. Repository

| Item | Value | Label |
|---|---|---|
| `main` | `52310f7100d6a2bbaf15f8fb4805f9a6f0e0787c`, the merge of pull request 233. Same commit as the last reported baseline | EXECUTED |
| Working tree | Clean. The branch head `01b133a` has the same files as `main` | EXECUTED |
| Open pull requests | None | EXECUTED |
| Size | 525 tracked files. About 41,000 lines of Python outside tests and 46,000 in tests. `governance/ledger_postgres.py` alone is 5,669 lines | EXECUTED |
| Since `d47911b`, where the writer still held the owner's login | 67 commits, 126 files | EXECUTED |

Merged since `d47911b`, from the newest: 233 (HERALD, UAI-2, ZTS, opt-in), 226 (SIGNET, opt-in), 232 (CI speed), 230
(anchorless check, signer lock), 231 (sweep without the owner login), 229 (marked decisions), 228, 225, 227 (action
custody), 224 (refused swap), 223 (signed evidence), 222 (writer without the owner login).

## 2. Sibling repositories

| Repository | Pinned at | Its `main` today |
|---|---|---|
| HERALD | `9526075` | same |
| UAI-2 | `2cf9334` | same |
| ZTS | `0f61f88` | same |
| Enforcer | `e4d5688` | `82e6235` |
| SIGNET | `33bb342` (client) | `24bde90` |
| CNS | tag `v5.0.0` | `d090759` |
| DIT | `d4761d4` | `715fc43` |
| Conservation_Kernel | `cc42d3f` | `96319ac` |
| GSA-815 (uses Sentinel, not used by it) | | `d2f1838` |

What the differences mean is in `ADVERSARIAL_FINDINGS.md`.

## 3. Tests and CI

| Run | Result | Label |
|---|---|---|
| CI `test` on pull request 233, `01b133a` (same files as `main`) | 3,008 passed, 0 failed, 0 skipped in the main run. BISG run 16 passed, 6 skipped (they need a Census key). Ruff, bandit and the freshness check clean | INSPECTED, job log |
| CI `deps`, `secrets`, `container` on `main` `52310f7` | Passed | INSPECTED |
| CI `test` on `main` `52310f7` | Still running when this was written | INSPECTED |
| Full suite on `01b133a`, local, Python 3.12, PostgreSQL 16, Redis | 3,008 passed, 0 failed; BISG 16 passed, 6 skipped | EXECUTED |

Not covered by any of these: a real AI provider, a real second machine, a run lasting days, Kubernetes, a mail sender.

## 4. Architecture map

```
customer system --> ingress (API keys) --> Redis queue --> worker
                                                            |  cassette: the declared rules
                                                            |  live lenses: Reg B, precedent, stated figures*, case facts*
                                                            |  governor: an AI model, asked only when issues are counted
                                                            v
                              signature: shared key, or SIGNET* --> ledger (PostgreSQL, append only, hash chained)
                                                                      |
                               head anchor file <--- writer           +--> twin shipper (read-only login) --> customer twin
                                                                      +--> verifiers: verify_chain, twin, offline receipts
                              letter release* (ZTS + Enforcer grant) <-- reads the decision in force
```

`*` is off unless configured. Letter release has no caller in this repository.

## 5. Security boundaries

| Boundary | Held by | What it stops |
|---|---|---|
| Owner login against runtime login | PostgreSQL grants and triggers, made by `bootstrap_ledger.py` | The writer rewriting, deleting, or switching protections off |
| Runtime login against read-only login | PostgreSQL grants | Programs that only read adding rows |
| Signature on named rows | HMAC key in the writer, or SIGNET's key outside it | Somebody with a database login, and no key, adding a row that counts |
| Head anchor | A file on the writer's volume | The database owner cutting rows off the end. **Not** the writer |
| Twin and custodian | The customer's own key and machine | Anybody here rewriting rows the customer already holds |
| Release grant | Enforcer's issuer, outside this repository | A letter leaving without approval of its exact text |

Whoever administers a host controls every program on it. Nothing here changes that.

## 6. Weaknesses already admitted in the repository's documents

- A writer that was taken over can add a false row and have it signed. SIGNET records it and does not judge it.
- SIGNET signs any head it is asked to. Nothing but a comparison of its log with the ledger finds a rewrite, and nothing
  runs that comparison on a schedule.
- Writer and database owner together can rewrite history and re-seal the anchor under the shared key.
- `timestamp` and `call_sid` are in no row's hash.
- Most signed kinds are signed over name, kind and place, and not over their content (`abv2`).
- A service signature is not a person's authorization.

What the review found beyond these is in `ADVERSARIAL_FINDINGS.md`. The scores, before and after, are in
`PRODUCTION_READINESS.md`.
