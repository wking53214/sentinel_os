> **⚠ Point-in-time snapshot — not maintained.** Documented baseline `68cadfb` (July 29, 2026). Much has landed since — PRs #28–#45 as of 2026-09-03: the keyed `authorized_by` ledger attestation with key rotation, the persisted observed-event layer, the **extraction of the IVR/Iceberg application to the [GSA-815](https://github.com/wking53214/GSA-815) repo** (2026-08-28) — its standalone simulator, `Domain/` `Sim/` `Engines/` `Model/` `observe/` tree, Twilio ingestion, Claude governor client, and queue/staffing/Bayes layer are no longer in this repo — the mandatory `conservation/` boundary, and a widened CI gate set. Treat every directory map, module inventory, test count, and CI description below as historical. For current state see the [repository root README](../../README.md) and **[POST_SNAPSHOT_CORRECTIONS_2026-09-03.md](./POST_SNAPSHOT_CORRECTIONS_2026-09-03.md)**, which reconciles the specific quantitative claims (test totals, the security-scan framing, the mortgage-cassette-in-CI question) a present-day reader would otherwise take as current.

---

# DOCUMENT 8 — OPERATIONS RUNBOOK

> **Status: historical snapshot.** This document describes an older layout of the sentinel_os tree. Several file and folder names it cites (for example `Engines/`, `Sim/`, `api_server_resilient.py`) are not in the current repository, so treat its file-level claims as unverified. For the current layout, see `README.md` and `STACK.md` in the repository root.


**System:** Sentinel OS
**Repository:** `github.com/wking53214/sentinel_os`
**Documented baseline:** `origin/main` at commit `68cadfb`, July 29, 2026
**Documentation pass:** Pass 3, Round 2
**Source authority:** `SENTINEL_OS_REPOSITORY_INVENTORY.md`, `SENTINEL_OS_DIRECTORY_MAP.md`, `SENTINEL_OS_QUICK_REFERENCE.md`, `SENTINEL_OS_TECHNICAL_ARCHITECTURE_MAP.md`

**Classification:** `FACT` = stated in a source document · `DERIVED` = follows from two or more documented facts · `INTERPRETATION` = reasonable reading, not established · `UNKNOWN` = not in the sources.

**Scope discipline.** This runbook contains only procedures the source documents describe. Where an operational procedure a production system would require is absent, it is marked `UNKNOWN` and left empty. No procedure has been reconstructed, inferred from convention, or filled in from general practice. §10 is therefore a substantial part of this document and is the most operationally significant section in it.

**Correction notice (v3).** A subsequent verification pass against the live repository found that commit `d881bc0` moved the twin-replica tests into CI with native PostgreSQL and OS-identity provisioning. The error-diagnosis entry below describing `test_twin_live.py` failures is a still-valid local-environment procedure and is unchanged; the separate claim that these tests are excluded from CI has been corrected and marked `VERIFIED`.

---

## 0. READER FRAME

**AUDIENCE**
System operator, site reliability engineer, platform engineer taking on-call responsibility.

**READER QUESTIONS**
1. How do I start it, and what must already be running?
2. How do I know it is healthy?
3. What breaks, and what do I do when it does?
4. What am I not allowed to do?
5. What must a human do that nothing does automatically?
6. What happens at three in the morning when the alert fires?

**DECISION OBJECTIVE**
Determine whether this system can be accepted into an operational support model as documented — and identify what must be written before it can be.

**TRUST FAILURE**
This reader loses confidence, and should refuse the handover, if the following are not stated at the top:

- `UNKNOWN` There is no documented response procedure for the system's central control firing. Chain verification returns a clean-or-dirty result with findings; no source describes what an operator does when it comes back dirty.
- `UNKNOWN` No monitoring, alerting, or observability is documented. `FACT` The only dashboard-related code in the repository — a Grafana export path — was removed as dead code on July 25.
- `UNKNOWN` No backup or restore procedure is documented. The only recovery path described anywhere is to drop the primary ledger table and rebuild from the replica.
- `UNKNOWN` No on-call model, escalation path, incident procedure, capacity guidance, or rollback procedure is documented.
- `FACT` The obligation sweep, which produces the fairness evidence, is operator-invoked. No scheduler is documented.

`DERIVED` This is a development-grade operational document. Startup, configuration, and error diagnosis are covered. Steady-state operation, observation, recovery, and incident response are not.

---

## 1. RUNBOOK COVERAGE

Legend: 🟢 documented and usable · 🟡 partially documented · 🔴 not documented

| Operational area | Coverage |
|---|---|
| Required services and versions | 🟢 |
| Configuration and environment variables | 🟡 — inconsistent variable naming, see §3 |
| Startup commands | 🟢 |
| Local deployment | 🟢 |
| Twin provisioning | 🟢 |
| Health checks | 🟡 — manual commands only |
| Known error diagnosis | 🟢 — four documented errors with remedies |
| Known operational defects | 🟢 |
| Human intervention points | 🟢 |
| Operational boundaries and restrictions | 🟢 |
| Response to a failed integrity check | 🟡, see §12 (added 2026-12-04); stated gaps in §12.7 |
| Monitoring and alerting | 🔴 |
| Backup and restore | 🔴 |
| Retention and archival | 🔴 |
| Secret management and key rotation | 🔴 |
| Scaling and capacity planning | 🔴 |
| Deployment, rollback, and release procedure | 🔴 |
| Shutdown and drain procedure | 🔴 |
| On-call, escalation, incident response | 🔴 |
| Disaster recovery beyond the replica | 🔴 |
| Scheduled job orchestration | 🔴 |

---

## 2. REQUIRED SERVICES

`FACT`

| Service | Version | Purpose | Notes |
|---|---|---|---|
| PostgreSQL | 16 | Primary ledger and twin replica | Version pinned explicitly in CI and compose. Twin security uses Unix-socket peer authentication |
| Redis | 7 | Rate limiting and learning-loop belief state | Version pinned explicitly. Fail-open: falls back to in-memory if unreachable |
| TLS certificate | — | Sealed-envelope encryption for the twin | Ephemeral; generated at runtime if absent at `certs/cert.pem` and `certs/key.pem`; self-signed |

**Database roles** `FACT`

| Role | Purpose | Privileges |
|---|---|---|
| `iceberg` | Primary ledger owner | Owner; used by development and CI |
| `ledger_reader` | Production runtime identity | SELECT and INSERT only |
| `ledger_readonly` | The twin shipper and the customer's detector | SELECT on the ledger only |
| `sentinelsvc` | Twin security domain | `UNKNOWN` — privileges not documented |
| `twincustodian` | Twin custody identity | `UNKNOWN` — privileges not documented |
| `twincustomer` | Twin security domain | `UNKNOWN` — privileges not documented |

**Ports** `FACT` API server default `8000` (configurable via `--port`). Twin receiver `7001` in all documented examples. `UNKNOWN` No network topology, firewall requirement, or ingress model is documented.

`DERIVED` **A topology question an operator must resolve before deployment.** The twin is reached over HTTP at `SENTINEL_TWIN_RECEIVER_URL`, implying network separation, while twin verification is documented as using Unix-socket peer authentication, implying same-host access. `UNKNOWN` Whether the twin runs on a separate host, and if so how peer authentication is satisfied, is not stated. This determines whether the independence control is real in a given deployment.

**Python dependencies** `FACT` Python 3.9+. `httpx` pinned below 0.28 due to an incompatibility with Anthropic SDK 0.116.0. Install with `pip install -r sentinel_os/requirements.txt` followed by `pip install "httpx<0.28"`. Other required packages: `cryptography`, `psycopg2-binary`, `redis`, `anthropic`, plus `pytest`, `ruff` pinned at 0.15.22, and `bandit` for verification.

---

## 3. CONFIGURATION

`FACT` Production environment variables:

```bash
ICEBERG_LEDGER_DSN="postgresql://ledger_reader:PASSWORD@postgres:5432/iceberg"
# Runtime identity: ledger_reader (SELECT + INSERT only)
# Fail-closed: RuntimeError if unset, or if the identity is the table owner or a superuser

ICEBERG_REDIS_URL="redis://redis:6379/0"
# Rate limiting and belief-state persistence
# Fail-open: in-memory fallback if unreachable

SENTINEL_TWIN_RECEIVER_URL="http://twin-replica:7001"
SENTINEL_TWIN_REPLICA_ID="sentinel-primary-1"
SENTINEL_TWIN_SHIP_TOKEN="<sealed-envelope-keymat>"
# The older name SENTINEL_SHIP_TOKEN is still read when this one is unset.
# Both set to different values: the worker and the sweep CLIs refuse to start.
```

`FACT` **A naming inconsistency an operator will hit immediately.** The configuration section documents `ICEBERG_LEDGER_DSN`, while the documented startup error reads `RuntimeError: ICEBERG_LEDGER_RUNTIME_USER not set`. `UNKNOWN` Whether these are two separate variables, or one variable documented under two names. Both appear in the same source document.

`FACT` The twin ship token holds sealed-envelope key material and is supplied as an environment variable. `UNKNOWN` No key management, rotation procedure, or secret-store integration is documented.

`FACT` Documented command examples embed credentials inline, and the development and CI credentials are `iceberg` / `iceberg`.

---

## 4. SYSTEM STARTUP

> **Do not use the commands in this section or in section 5.** They name programs that no longer exist (`api_server_resilient.py`, `scripts/twin_migrate.py`, `scripts/twin_sync_worker.py`, `Tests/test_governance_verification.py`), and the worker takes no `--ledger-dsn`. Start, upgrade and check the system with [`sentinel_os/DEPLOYMENT.md`](../../sentinel_os/DEPLOYMENT.md). The parts of this section on loan results, the cohort sweep and the Binding Precedent lens, and section 12, are newer and current.

### Production services

`FACT` **Ingestion worker** — processes call records, judges, records outcomes:

```bash
python sentinel_os/sentinel_worker.py \
  --ledger-dsn "postgresql://iceberg:iceberg@localhost/iceberg" \
  --redis-url "redis://localhost:6379"
```

`FACT` **API server** — judge, explain, and ledger-query endpoints:

```bash
python sentinel_os/api_server_resilient.py \
  --port 8000 \
  --ledger-dsn "postgresql://iceberg:iceberg@localhost/iceberg"
```

`FACT` Both entry points run under the `ledger_reader` identity and are documented as fail-closed on identity misconfiguration.

`UNKNOWN` No process supervision, service unit, restart policy, startup ordering requirement, or readiness gate is documented for either service.

`UNKNOWN` No authentication or authorization for the API server is described in any source. An operator exposing port 8000 has no documented access-control model.

### Batch simulator

`FACT` Requires no database; uses an in-memory ledger:

```bash
python sentinel_os/Sim/iceberg_complete_simulator.py \
  --batch-size 1000 \
  --cassette cassettes.ivr_cassette
```

`FACT` Batch completion order is not guaranteed stable — `run_batch()` in `Sim/cluster_runner.py` is annotated as not stable-order.

### Local deployment

`FACT`

```bash
docker-compose run --rm ledger-bootstrap   # once, and after an upgrade
docker-compose up
# Provisions: postgres:16, redis:7, sentinel-api
# Healthcheck: pg_isready, 30s timeout
```

`FACT` **Known issue, pre-existing:** `depends_on` waits only for container start, not for database readiness. The documented mitigation is the `pg_isready` healthcheck.

### Twin provisioning

`FACT` Requires elevated privileges; provisions operating-system identities and PostgreSQL roles:

```bash
sudo scripts/twin_ensure_services.sh
```

`FACT` Twin schema migration:

```bash
python scripts/twin_migrate.py --action migrate
```

`FACT` Continuous replication of primary to twin:

```bash
python scripts/twin_sync_worker.py --ledger-dsn ... --receiver-url ...
```

`UNKNOWN` Whether the sync worker is intended to run continuously as a service or to be invoked periodically. No scheduling, supervision, or lag-monitoring guidance is documented.

### Cohort equity sweep

`FACT`

```bash
# SEALED_CHANNEL_RUNTIME_USER and SEALED_CHANNEL_RUNTIME_PASSWORD set; no owner login
python sentinel_os/obligation_sweep.py \
  --ledger-dsn "postgresql://ledger_readonly:...@localhost/iceberg" \
  --receiver-url "http://twin:7001" \
  --replica-id sentinel-primary-1 \
  --domain lending:mortgage
```

`FACT` Supports a domain filter and a dry-run mode. Fetches resolved obligations, groups them by domain and obligation kind, runs compliance dimensions 4–6, and posts results to the twin for recording.

`UNKNOWN` What triggers this in a running deployment. The CLI is operator-invoked and no scheduler, cron entry, or orchestration is documented.

`FACT` Each cohort review carries `governance_split`: how many of its resolved obligations came from a decision recorded with a governor, without one (below the trigger, while the precedent lens is inserted), or not found on the ledger. The findings still cover the whole cohort.

`DERIVED` This is the procedure that produces the system's fairness evidence, and its execution depends entirely on an operator remembering to run it. An examiner asking whether cohort reviews are current is asking about operator diligence, not about an automated control.

### Loan results and the outcome schedule

`FACT` Every recorded mortgage decision owes a 3-year outcome, and nothing closes it except a recorded result. `loan_results.py` reads a results CSV from the servicing system (the id column, default `loan_number`, plus `resolution_type`, `resolution_date`, `outstanding_balance_at_resolution` and `recovery_amount`), finds each loan's live decision on the primary, and records the result on the twin. Only an open obligation with a resolution the cassette classifies (`paid_in_full`, `involuntary_closure`) is written; every other row is reported with why, and a re-run writes nothing new:

```bash
python sentinel_os/loan_results.py --results results.csv --provenance verified \
  --ledger-dsn "postgresql://..." --receiver-url "http://twin:7001" \
  --replica-id sentinel-primary-1 --dry-run
```

`FACT` `--provenance` is required: `verified` for results from the servicing system of record, `attested` for results someone vouches for, `estimated` only with `--method`. Forbearance and permanent modification are not results; a modification abandons the old obligation through `obligation_supersession.py`. The twin must have derived the obligation first (`POST /replica/{id}/obligations/derive`), or the loan is reported as not derived.

`INTERPRETATION` A schedule, in order, since each step reads what the one before wrote. Nothing in this repository runs it; a deployment needs a scheduler (cron, a Kubernetes CronJob) to:

| When | What | Why |
|---|---|---|
| Continuously | `twin_sync_worker.py` | Ships decisions to the twin |
| Daily | `POST /replica/{id}/obligations/derive` | Opens the obligation for each shipped decision |
| Daily | `obligation_supersession.py` | Abandons the obligations of modified loans |
| On each servicing export (at least monthly) | `loan_results.py --dry-run`, review the reported rows, then without `--dry-run` | Closes obligations with real results |
| Monthly, after the import | `obligation_sweep.py` | Runs the fairness dimensions over the resolved outcomes |

`DERIVED` Without the import, every obligation becomes overdue at 3 years and the sweep has nothing resolved to test. Check `GET /replica/{id}/obligations` for `overdue` in its summary after each run.

### Binding Precedent lens (watch-only)

`FACT` Off unless both variables are set. Each reviewer runs the keygen once; the private key file stays with that reviewer and only the public half goes into the roster the operator holds:

```bash
python sentinel_os/precedent_rulebook.py keygen placeholder_reviewer_1 \
  --roster /etc/sentinel/precedent_roster.json --private-key-out ~/reviewer_1.key
SENTINEL_PRECEDENT_RULEBOOK=sentinel_os/rulebooks/mortgage_precedent.placeholder.json
SENTINEL_PRECEDENT_ROSTER=/etc/sentinel/precedent_roster.json
```

`FACT` The worker refuses to start when only one is set, when the roster holds fewer than two distinct reviewer keys, or when the rulebook asks for anything but watch-only (every finding a flag). The lens is inserted live, so its entry is sealed with each recorded decision. Nothing it finds, and no error inside it, stops a decision: a check that fails is a `precedent_check_failed` flag and the decision is recorded with no entry. (A ledger that cannot write the flag stops the decision, as it stops every write.) While it is inserted, every decision it screens is recorded, including those below the governance trigger, marked `governed` false with no governor consulted, and each opens the cassette's outcome obligation (36-month loan performance for mortgage), as a governed decision does; expect the ledger's decision count, and the open obligations awaiting loan results, to rise to the full decision volume. Loan results must be fed back for these loans too, or their obligations age into overdue. A changed decision resubmitted under an episode id already used is refused as `episode_conflict`: with 409 at `POST /submit-decision` while the queue holds that id (24 hours after it is done, by default), and by the worker dead-lettering it after that; resubmit it under a new episode id, or, to correct the recorded decision, resubmit it with `"correction": true` (the boolean). A declared correction is queued under its own job id (the episode id, `.correction.`, then the payload's SHA-256), and the worker records it as a new decision whose `replaces_hash` names the newest one under that id when its content differs from that newest one: the correction is judged against the decision it replaces, the precedent casebook then counts only the correction, a reviewer signature stays used after its decision is replaced, `obligation_supersession.py` abandons the old loan's obligation on its next run, and the loan results importer closes the correction's, unless the loan's result was already recorded against the replaced decision, which stands. A correction carries its events under new event ids; one that re-sends an event id already recorded is dead-lettered as `correction_events_recorded`. A correction the lens cannot compare (a factor missing) is flagged and replaces no precedent. A reviewer who signed the decision being corrected cannot acknowledge the correction with the same reason (the signature is the same bytes, refused as reused). A redelivery of the same content, an earlier correction's included when it carries events, is still acked as already done. The placeholder rulebook is logged as a warning at start. Give the customer's witness the same lens: `python sentinel_os/precedent_rulebook.py spec --rulebook ... --roster ... > lens.json`, then `twin_detector.py --lens lens.json`.

`FACT` A changed roster, or any change to the lens itself (name, regulation, authority, profile), under the same version is refused at insertion: real values are a new version, which starts an empty casebook. A change to the rulebook's other entries (`excluded_fields`, `placeholder`) is not part of the lens and is not refused there.

`FACT` To stop a reviewer's key counting, run `python sentinel_os/scripts/record_reviewer_revocation.py --lens <identity> --reviewer <name> --by <who decided> --roster <roster file>`. With `--roster`, a name that file does not declare is refused before anything is written; without it the command records the name as given and says it was not checked. The ledger seals the roster's hash, not its names, so the file you give is the operator's copy. One reviewer signature acknowledges one decision: a signature already recorded on an earlier entry is refused as `signature_reused`.

`FACT` Before any profile may block (the shipped rulebook refuses it): a profile with `on_break` `block` blocks a decision it cannot compare too (`on_not_comparable` defaults to `on_break`, and `block` with an explicit `flag` is refused).

### Connections to HERALD, UAI-2 and ZTS

`FACT` All off until configured. `SENTINEL_HERALD_KEYS` turns on the check of stated figures, and `SENTINEL_AI_REVIEW_FIELDS` the AI reviewer that is shown the fields you list, which sends those values to the provider. Half a configuration, a protected field name or a missing package stops the worker at start. With `SENTINEL_AI_REVIEW_ON_CONCERN=block`, a provider outage withholds every denial it is asked about. Setup, limits and the letter release: [`docs/CONNECTIONS.md`](../CONNECTIONS.md).

### Cassette deployment

`FACT` Three documented steps: tag and version the cassette (`git tag -a cassettes/mortgage-v1.0.0`); allow the harness to hash-check and refuse a mismatch at deployment time; then confirm binding in the ledger:

```sql
SELECT DISTINCT cassette_version FROM ledger_entries
WHERE cassette_version LIKE 'lending:mortgage:%';
```

`UNKNOWN` No rollback procedure for a cassette deployment is documented. `DERIVED` Given that records are bound to the code hash, a rollback has evidentiary consequences the sources do not address.

---

## 5. HEALTH SIGNALS

`FACT` Four documented manual checks:

```bash
# Ledger is reachable and accumulating
psql -U iceberg iceberg -c "SELECT COUNT(*) FROM ledger_entries;"

# Twin is synchronized and serving
curl http://twin:7001/replica/sentinel-primary-1/obligations | jq .

# Belief state is persisting
redis-cli GET "bayes:intent_stats:billing" | jq .

# Full governance verification suite
python -m pytest Tests/test_governance_verification.py -v
```

`FACT` Chain integrity can be verified programmatically:

```python
clean, findings = ledger.verify_chain()
```

`FACT` `docker-compose` provides a `pg_isready` healthcheck with a 30-second timeout.

`UNKNOWN` No metrics endpoint, structured logging specification, log destination, dashboard, alert threshold, service-level objective, or automated health probe for the application itself is documented. `FACT` The repository's only dashboard-related code — a Grafana export path — was removed as dead code on July 25.

`DERIVED` Every health signal above is a command a human runs. Nothing observes this system continuously.

---

## 6. FAILURE STATES AND DOCUMENTED RESPONSES

`FACT` Four documented errors with remedies:

| Error | Documented cause | Documented remedy |
|---|---|---|
| `RuntimeError: ICEBERG_LEDGER_RUNTIME_USER not set` | Runtime identity not configured; fail-closed by design | Set the runtime identity to the `ledger_reader` role |
| `cassette_version_conflict: governance_decision hash mismatch` | Running decision logic does not match the hash bound to stored records | **Never drop `ledger_entries`** (an older version of this table said to). The code changed and its version label did not: give the cassette a new label, or go back to the code that was bound. If nobody changed the code, go to section 12 |
| `permission denied for ledger_entries` | Runtime role lacks required grants | Verify the role holds SELECT and INSERT — not UPDATE or DELETE |
| `test_twin_live.py: psycopg2.OperationalError` | Twin identities not provisioned; requires Unix-socket peer authentication | Run `./scripts/twin_ensure_services.sh` |

**Fail-closed conditions** `FACT` The system refuses to operate — rather than degrading — when: the runtime identity is unset; the runtime identity is the table owner or a superuser; a cassette declares a parameter belonging to a disabled capability; or a cassette's code hash does not match its binding.

**Fail-open condition** `FACT` One exception: Redis. If unreachable, rate limiting and belief-state persistence fall back to in-memory behavior. `DERIVED` An operator should know that losing Redis is silent, not loud, and that the rate limiter's backing store can disappear while the system continues to serve.

---

## 7. KNOWN OPERATIONAL ISSUES

`FACT`

| Issue | Impact | Documented workaround |
|---|---|---|
| `docker-compose` `depends_on` does not wait for database readiness | Startup race | `pg_isready` healthcheck |
| PostgreSQL or Redis daemon reaped mid-container | Occasional test and runtime failures | Restart the daemon before running the suite |
| `test_api_server_v2.py::test_L11_frozen_redis_health_stays_alive` flaky | Wall-clock latency assertion fails under load; passes in isolation | None documented |
| PostgreSQL constructor lock optimization | Known issue, left unfixed by decision | None documented |
| `run_batch()` not stable-order | Batch completion order varies | None documented |
| Node-naming coupling — queue and agent detection by substring | Documented limitation, out of scope | None documented |
| ~~Twin tests excluded from CI~~ — resolved, `d881bc0` | `VERIFIED` (corrected in v3) No longer an open issue. Native PostgreSQL and OS-identity provisioning were added to the CI job specifically to run these tests; they now execute on every commit | None needed |
| Live ingestion unimplemented | No live call ingestion from the external provider | Use mock call records or a custom webhook |
| Geographic-equity dimension unwired | The sources state redlining is not prevented in real decisions | Apply the prepared patch, unapplied as of baseline |
| AI-explanation executor stubbed | No real explanation fallback | Use mock or cached explanations |

---

## 8. HUMAN INTERVENTION POINTS

`FACT` Operations that require a person, with no automation documented:

1. **Applying patches.** Three prepared patches await application by the single documented individual.
2. **Running the cohort equity sweep.** Operator-invoked; no scheduler documented.
3. **Provisioning twin identities.** Requires `sudo`.
4. **Twin schema migration.** Explicit `--action migrate` invocation.
5. **Running chain verification.** On demand only.
6. **All health checks.** Every documented signal is a manual command.
7. **Deciding cassette scope and configuration.** Which compliance dimensions are enabled is a configuration decision, and three of six are off or unwired by default.
8. **Confirming cassette binding after deployment.** A manual SQL query.
9. **Restarting reaped database or cache daemons.**

`FACT` One named individual is the only human role documented anywhere in the sources. `UNKNOWN` Whether any other operator exists, and whether any approval or separation-of-duties requirement applies to any of the nine operations above.

---

## 9. OPERATIONAL BOUNDARIES

`FACT` What the running system cannot do, by design:

- Cannot update or delete ledger rows. The privilege is not held and a database trigger forbids it.
- Cannot start with an unset, owner, or superuser identity.
- Cannot load a cassette with undeclared parameters or a mismatched code hash.
- Cannot let a regulatory lens make an outside call during judgment.
- Cannot take effect before a compliance disclosure is written.
- Cannot let the governance verdict influence routing behavior.

`FACT` What an operator must not do, derived from documented constraints:

- Do not grant the runtime role UPDATE or DELETE. `DERIVED` It would defeat the immutability control that the entire evidentiary claim rests on.
- Do not run production as the `iceberg` owner. `FACT` Startup refuses this.
- Do not modify governance code without bumping the cassette version. `FACT` A hash change without a version bump produces a conflict whose only documented remedy destroys and rebuilds the primary table.
- Do not treat the simulator as a production path. `FACT` It has no ledger at all.

`UNKNOWN` No documented guidance exists on maximum throughput, connection pooling, concurrent worker count, ledger table growth expectations, or partitioning for a table that is append-only and never pruned.

`DERIVED` That last gap compounds over time. An append-only table with no documented retention, archival, or partitioning strategy, holding records whose obligations run for years, has a growth trajectory nobody has written down.

---

## 10. NOT DOCUMENTED — OPERATIONAL GAP REGISTER

`UNKNOWN` for every item except Integrity response, which §12 now answers. Recorded as absences in the source material, not as recommendations.

**Observation**
No monitoring, alerting, metrics endpoint, log aggregation, structured-logging specification, dashboard, service-level objective, or automated health probe. `FACT` The only dashboard-related code was removed as dead code.

**Integrity response**
`VERIFIED` Closed 2026-12-04 (history-sweep finding DR-G4-012). The procedure for a chain verification that returns dirty is §12: detection, what is halted, what is preserved, how to read each finding, the twin cross-check, decision and resumption. It is written against the live code, not the source documents. What it still cannot answer, including who decides and how a verification is recorded, is listed as stated gaps in §12.7.

**Data protection**
No backup procedure. No restore procedure. No restore testing. No retention policy. No archival strategy. No encryption at rest. No read-access logging.

**Secrets**
No key management, no rotation procedure for the twin ship token or the TLS material, no secret-store integration. `FACT` Key material is supplied by environment variable and the TLS certificate is self-signed.

**Availability**
No high-availability model, no failover procedure, no disaster-recovery plan beyond the twin, no recovery-time or recovery-point objective. `DERIVED` The twin is documented as both the tamper detector and the sole recovery source, and no procedure verifies its completeness before it is relied upon.

**Change management**
No deployment procedure beyond `docker-compose up`. No release process, staging environment, rollback procedure, canary or blue-green approach, or migration path for the append-only ledger.

**Capacity**
No throughput figures, load-test results, capacity planning guidance, resource sizing, or growth projections. `FACT` The only load-related datum in the sources is that one latency test is flaky under load.

**Lifecycle**
No graceful shutdown or drain procedure. No documented startup ordering between the worker, the API, and the sync worker.

**Access control**
No authentication or authorization model for the API. No role-based access control above the database layer. No audit trail of who read what.

**Support model**
No on-call rotation, escalation path, incident classification, severity definitions, post-incident process, or runbook for any outage scenario.

**Scheduling**
No orchestration for the cohort sweep or the twin sync worker, both of which are documented as manually invoked and both of which produce evidence the system's claims depend on.

---

## 11. THE MISSING PROCEDURE THAT MATTERS MOST

`DERIVED` One gap stands apart from the rest of §10, and an operator should not accept a handover without it.

The system's purpose is to detect tampering. It can detect tampering — through hash chaining, three independent recomputations, and an independently held replica. `FACT` Verification returns a clean-or-dirty result together with findings.

`UNKNOWN` No source document describes what happens next. There is no documented notification path, no preservation procedure, no requirement to halt writes, no forensic capture step, no escalation, no decision authority, and no record that a verification took place at all.

`INTERPRETATION` A detection capability with no documented response is a capability that produces an alarm nobody has decided how to answer. Every other gap in §10 is a normal maturity gap for a system of this age. This one sits directly on the system's reason for existing.

`VERIFIED` (2026-12-04) §12 now supplies this procedure, written against the live code. What the code still does not support is listed in §12.7.

---

## 12. INTEGRITY RESPONSE PROCEDURE

Added 2026-12-04 to close history-sweep finding DR-G4-012. Unlike the rest of this document, this section was written against the live code at `origin/main` `7ff6d26`, not the Pass 3 source documents. `VERIFIED` marks a statement read in the current code or its current docs. `DERIVED` marks a consequence of two or more verified facts. `GAP` marks something the procedure needs that nothing in the repository provides; it is stated, not filled in. Paths are relative to `sentinel_os/` unless they start with `tools/`.

This section extends the five-step summary in `sentinel_os/DEPLOYMENT.md` ("Ledger integrity incidents") and agrees with it. Where either disagrees with the code, the code is the authority.

### 12.1 How a failure is detected

`VERIFIED` Five commands can report an integrity failure:

| Command | What it checks | A failure looks like | Exit code on failure |
|---|---|---|---|
| `python3 scripts/verify_ledger.py [--db NAME]` | `PostgreSQLLedger.verify_chain(mode="audit")` over every row of `ledger_entries` | `verify_chain ..... FAILED`, then one `  ! Entry N: ...` line per violation | 1 |
| `scripts/ledger_backup_verify.sh [OUTFILE]` | dumps the ledger, restores it into a throwaway database, runs `verify_ledger.py` on the copy | failure at its step `[3/3]` | non-zero |
| `python3 twin_detector.py ...` | the live primary's hash feed against the customer's replica (§12.5) | `"verdict": "FINDINGS"` | 2 |
| `python3 twin_probe.py ...` | the detector plus the replica's custody log | `"conformant": false` | 2 |
| `python3 tools/verify_receipts.py --export ... --anchor ... --trusted-fingerprints ...` | an export from `scripts/export_ledger.py`, offline, with the witness's own checks from `twin_custody.py` | `TAMPERED`, `TRANSPLANTED`, `SEED_FORGED`, `TRUNCATED` or `UNATTESTED`, with the first failing row only | 1 (2 when no trusted key material is held) |

**Reading `verify_ledger.py`.** `VERIFIED`

- Exit 1 is also what Python returns on an uncaught exception, for example an unreachable database or a ledger that refuses to start. Only the `verify_chain ..... FAILED` line means the check ran and found violations; a traceback means it did not run. Exit 2 is an argument error: `ICEBERG_LEDGER_RUNTIME_PASSWORD` is not set.
- Lines prefixed `?` are the separate `unscreened` list (lens floor, `AUDIT_PLAYBOOK.md` 7.9). They are not violations and do not change the exit code, unless a `floor_policy` row has set the lens floor to `enforced`; rows after it are reported as `!` violations. A `?` line alone is a screening question for the explanation 7.9 asks for, not an integrity incident.
- Read the `entries` line too. On an empty table `verify_chain` runs its anchor check whenever the anchor file at `ICEBERG_LEDGER_ANCHOR_PATH` exists, so a full wipe (`AUDIT_PLAYBOOK.md` H5) under an anchor that sealed rows prints `FAILED` with `Chain: TRUNCATED (the chain holds 0 row(s) but the anchor sealed N; ...)`, the same detail `tools/verify_receipts.py` prints for an empty export. With no anchor configured, or with the anchor file removed as well, an empty table still returns `ok` with zero entries. Zero entries on a ledger that has carried traffic is a failure, whatever the `OK` says.
- A verification run writes nothing. The script opens the ledger with `append_policy_marker=False` (asserted by `test_verify_ledger_readonly.py`).
- Strict mode: `verify_chain()` with no argument runs `mode="strict"` and raises an exception carrying the whole violation list instead of returning. Any other mode returns one dict, `{"ok", "entries", "violations", "unscreened", "unevidenced", "downgraded", "unobligated", "unlisted"}`; the last five are reports, printed as `?` lines, and `unobligated` names a decision whose sealed policy enables outcome obligations but which owes none (its loan would never be followed), and `unlisted` names an observed event that no signed decision lists, so it was added outside a decision. The `clean, findings = ledger.verify_chain()` form in §5 does not match the current code.
- Run it with the writer's configuration, or checks are skipped or misreported. The ledger refuses to start without `ICEBERG_LEDGER_ATTESTATION_KEY` unless the dev-only override is set, and with no key held the `authorized_by` checks do not run. A key missing from `ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS` makes every row it signed report `unrecognised key` (DEPLOYMENT.md, "Key rotation"). The `TRUNCATED` check runs only when `ICEBERG_LEDGER_ANCHOR_PATH` is set, and the ledger checks at startup that the anchor's directory is writable, so point it at a copy of the anchor in a writable directory (§12.2 step 2).

`GAP` Nothing runs any of these on a schedule or raises an alert. Detection is a person running a command, or a backup job that has `ledger_backup_verify.sh` wired in, which DEPLOYMENT.md ("Backups") asks for and the repository does not do. This is the Observation gap in §10.

### 12.2 First actions: stop writes, preserve evidence, change nothing

1. **Stop the writers.** `VERIFIED` In the `docker-compose.yml` profile the `worker` service (`sentinel_worker.py`) is the process configured with ledger credentials and the anchor volume; it appends every governed decision. The ingress's human-review routes append `human_selection` rows through `human_review_ledger.py` wherever the ingress is given the runtime account's login; the compose profile gives it none. Stop the worker, and the ingress too if it has ledger credentials: `docker-compose stop worker` (add `ingress` as needed). Jobs not yet processed stay in the Redis transmission queue, and a job whose ledger write fails is never acked (COMPLIANCE.md, "Incident Response"). `GAP` There is no read-only or maintenance mode: the ledger has no switch that refuses appends while leaving reads up, so halting writes means stopping processes. There is no inventory of writers outside the compose profile (for example a GSA-815 deployment, `run_mortgage_population.py`, or a direct caller of `governance_harness.py`); whoever runs them must stop them.
2. **Copy the head anchor before anything else.** `VERIFIED` After every successful append the writer atomically rewrites the file at `ICEBERG_LEDGER_ANCHOR_PATH` (compose: `/var/lib/sentinel/anchor/ledger.anchor` on the `ledger_anchor` volume, mounted on the worker only) with the signed head hash and row count. It is the only record outside the database of what the head was. Copy it out once the writers have stopped. A writer that finds the anchor and the ledger in disagreement leaves the file as it is and stops; it starts again only on the right anchor or after a person runs `scripts/accept_and_reseal_anchor.py` (DEPLOYMENT.md, "When the ledger and its anchor disagree"). Before December 30, 2026 one append after the tampering replaced the anchor, so an anchor written by an older version can fit a damaged chain.
3. **Snapshot the database.** `VERIFIED` A plain `pg_dump` (DEPLOYMENT.md step 1). `scripts/ledger_backup_verify.sh OUTFILE` also writes a custom-format dump to `OUTFILE`; on a dirty chain it keeps that file and exits non-zero at step `[3/3]`, which is the expected result here.
4. **Export the rows.** `VERIFIED` `python3 scripts/export_ledger.py --out <file>` writes every shipped column of every row, in id order, to one JSON file that later checks can read with no database connection. It is the input to `tools/verify_receipts.py` (§12.4).
5. **Keep the output.** Save the full `verify_ledger.py` output (every `!` and `?` line), the detector or probe JSON if run, and the commit of the deployed code. `DERIVED` The canonical form each record kind hashes is defined in code, so a verifier at a different commit can disagree with the writer.
6. **Do not repair anything.** `VERIFIED` Do not UPDATE, DELETE or re-insert rows, and do not disable the immutability triggers to do it. The runtime role cannot (SELECT and INSERT only). The table owner can, with `ALTER TABLE ledger_entries DISABLE TRIGGER USER` (`AUDIT_PLAYBOOK.md` §2), and that is the act this procedure exists to detect. There is no per-row re-signing (DEPLOYMENT.md). `DERIVED` A hand repair cannot be told apart from tampering afterwards and destroys the evidence. Do not run the §6 remedy "drop `ledger_entries` and rebuild from the twin": the error string it cites does not occur in the current code, and `GAP` no tool in the repository rebuilds a primary from a replica.
7. **Do not change the writer's key set during the freeze.** `VERIFIED` A new current key makes the next ledger start append an `attestation_policy` marker, which is a write. Removing a key from `..._KEYS_PREVIOUS` turns every row it signed into `unrecognised key`. Key changes on the writer belong to the resume decision (§12.6). Setting keys on the verifier only, for analysis, writes nothing (§12.4).
8. **Leave the twin as it is.** `VERIFIED` Do not requeue or force dead-lettered deliveries. `twin_failure_taxonomy_v1.md` §4: a `409` means the replica already holds a different row at that id; investigate before forcing.

### 12.3 Reading each violation

`VERIFIED` from `verify_chain` in `governance/ledger_postgres.py`. `N` is the row id.

| Violation text | What the code checked | What it can mean |
|---|---|---|
| `Entry N: chain broken (prev_hash mismatch)` | row N's `previous_hash` against row N-1's stored `current_hash` | a row inserted, deleted or reordered between them, or N-1's `current_hash` changed. Run the row-count continuity query in `AUDIT_PLAYBOOK.md` §3 for id gaps |
| `Entry N: content hash mismatch (stored=..., recomputed=...)` | SHA-256 of the canonical form rebuilt from row N's columns against its stored `current_hash` | content changed after it was written, storage corruption, a restore from a bad source, or the verifier's canonical form for that record kind no longer matching the writer's |
| `Entry N: hash recomputation failed (...)` | the canonical form could not be rebuilt at all, for example an unreadable JSON column | corruption or code drift; not tampering by itself |
| `Entry N: authorized_by attestation invalid (...)` | the HMAC over the `authorized_by` claim, under the key the signature names | the claim changed after signing. Checked independently of the SHA-256 chain |
| `Entry N: authorized_by signed by an unrecognised key (...)` | the signature's key fingerprint against current, previous and retired keys | a key missing from the verifier's configuration, or a signature made with a key the deployment never held. Always a violation |
| `Entry N: authorized_by signed by a retired key and attestation is enforced (...)` | the signing key is in `..._KEYS_RETIRED` | history a distrusted key could have forged |
| `Entry N: UNATTESTED (...)` | an `authorized_by` claim with no signature after the first `attestation_policy` row, or a decision with no service name or no signature after the `decision_attestation` row, or a cassette binding with no name or no signature after the `binding_attestation` row, or a contract or disclosure row with no name or no signature over its content after the `evidence_attestation` row, or a row naming no one of a kind that always does (a contract approval, a supersession, a human selection) after the first `attestation_policy` row | a writer without a key, or a row added by someone without one |
| `Entry N: TRANSPLANTED (subject_digest ...)` | the row's `subject_digest` recomputed from its own `input_data` | a verdict moved onto content it was not issued for |
| `Entry N: SEED_FORGED (...)` | `shuffle_seed` re-derived under the held keys | the gate order was not chosen by the server |
| `Ledger: UNLOCKED (...)` | the append-only triggers and the runtime role's rights, read from the database's own records | a trigger is off, altered or missing now, or the role can do more than read and add. It says nothing about any one row; the rows are still checked. The writer refuses to start in this state (DEPLOYMENT.md) |
| `Entry N: TRUNCATED (...)` or `Chain: TRUNCATED (...)` | the rows against the head anchor | fewer rows than the anchor sealed, or a different hash at the anchored position: the tail was cut or the chain rebuilt. An unreadable or missing anchor is reported the same way |
| `Entry N: UNSCREENED (...; the lens floor has been enforced since entry M)` | a decision missing a live lens that screened earlier decisions for the node | a screening finding, not chain integrity (`AUDIT_PLAYBOOK.md` 7.9) |

### 12.4 Corruption, defect or tampering

**Rule out the verifier and its configuration first.**

- `VERIFIED` `unrecognised key` across a run of older rows, appearing right after a key change, is the rotation-order mistake DEPLOYMENT.md describes. Put the old key back in `..._KEYS_PREVIOUS` on the verifier and run it again.
- `VERIFIED` `Chain: TRUNCATED` naming an anchor that cannot be read is about the anchor file or its path, not the chain. Run again against the copy from §12.2 step 2.
- `VERIFIED` The code names a real false-positive class: a record kind with no matching branch in the verifier fails its own verification, "a false DIVERGE indistinguishable from tampering" in the code's words. `DERIVED` If every violation is on one `record_kind` and they start after a code change, suspect writer and verifier drift. List the kinds with `SELECT id, record_kind FROM ledger_entries WHERE id IN (...)`, then cross-check with the second implementation: `tools/verify_receipts.py` over the §12.2 export uses the witness's recomputation (`twin_custody.py`), not `ledger_postgres.py`. If it prints `VERIFIED` where `verify_chain` reports a content mismatch, the two recompute sites disagree; report that as a software defect through `SECURITY.md`, not as tampering. It needs the anchor and the trusted key fingerprints; each `attestation_policy` row records the fingerprint it was written under (`data->>'key_fingerprint'`).
- `VERIFIED` To see which rows a suspected key signed, run the verifier (not the writer) with that key in `ICEBERG_LEDGER_ATTESTATION_KEYS_RETIRED`; under enforcement its rows report `retired key` (DEPLOYMENT.md, "Key rotation" step 5).

**Signs of deliberate action.** `DERIVED` from what each check covers:

- An `authorized_by attestation invalid` row with no content hash mismatch on the same row: the claim is inside the hashed canonical form, so the stored `current_hash` was recomputed to match. Storage corruption does not recompute a SHA-256.
- `TRANSPLANTED` or `SEED_FORGED` on a row whose content hash verifies: the code describes both as catching an attacker who recomputes `current_hash`.
- A clean `verify_chain` together with a twin `DIVERGE` / `clear_hash_mismatch` on rows already witnessed, or a `TRUNCATED` against the anchor: a self-consistent rewrite (`AUDIT_PLAYBOOK.md` H3), which `verify_chain` alone cannot see.
- Twin `EXTRA`: rows the replica holds that the primary no longer has, the wipe class (H5).

**What leans toward corruption.** `INTERPRETATION` A single content hash mismatch or recomputation failure, chain links intact on both sides of it, no attestation, digest or seed finding, and a plausible cause such as a disk error, a failed migration or a restore (DEPLOYMENT.md step 3).

`GAP` The code cannot tell an in-place edit of one row from storage corruption of that row: both are one content hash mismatch. The only source of what the row originally said is the twin's encrypted copy (§12.5). And a clean `verify_chain` is not exoneration (H3, H5).

### 12.5 Using the twin, if configured

`VERIFIED` The twin ships only when `TWIN_TARGETS_FILE` names targets for the shipper; COMPLIANCE.md describes it as off by default. Without it, the primary-alone limit applies: a self-consistent rewrite or a wipe is detectable only through the head anchor, if one is configured, and a full wipe only through `tools/verify_receipts.py` (§12.1).

With a twin, run the detector on customer-side credentials:

```bash
python3 twin_detector.py --receiver-url <receiver> --replica-id <id> \
  --feed-dsn "<ledger_readonly DSN>" --read-token <customer read token> \
  [--submission-record <customer JSONL>] \
  [--key-file <custody A key> | --custodian-url <url> --sign-key-file <key>] \
  [--lens <lens JSON> ...]
```

With a decryption key the detector also runs, over the rows it opened, the lens, evidence and strictness floors and, for each `--lens` (the five values a Binding Precedent lens was built from), the precedent replay (`witness_checks.py`, the code `tools/verify_precedent.py` runs). They run only when the replica holds the whole chain from its first row; otherwise the report's `witness_checks` says why they did not. An enforced floor finding, a replay mismatch or a lens inserted with another content hash makes the verdict `FINDINGS`.

`twin_probe.py` takes the same flags, except `--lens`, and also verifies the replica's custody log. `VERIFIED` The read token and the decryption keys are the customer's; Sentinel does not hold them (COMPLIANCE.md, "External Witness"). Running it, and any deep verification, therefore needs the customer.

| Verdict / sub-cause | Meaning (`twin_failure_taxonomy_v1.md` §2) |
|---|---|
| `DIVERGE` / `clear_hash_mismatch` | the primary's hashes differ from what was witnessed: a rewrite after shipping |
| `DIVERGE` / `envelope_unopenable` or `payload_hash_mismatch` | the replica's own copy is damaged or altered (deep verification only) |
| `DIVERGE` / `cassette_snapshot_forgery` | the primary's `cassette_snapshot` differs from the witnessed copy (deep verification only) |
| `DIVERGE` / `call_sid_not_the_rows` | a row was shipped under another job's id (deep verification only) |
| `replica_linkage_break` | the replica's rows do not link and the primary shows nothing in between: a row deleted before it shipped, or altered |
| `MISSING` / `present_on_primary_not_replica` | not shipped: withheld, or lagging. Check `GET /replica/{id}/head` and whether the sync worker is running before reading it as tampering |
| `MISSING` / `absent_everywhere` | submitted by the customer, absent from the primary entirely (needs `--submission-record`). Ask `GET /job/{id}` first: a submission the worker refused, or a correction that changes nothing, has no decision row of its own |
| `MISSING` / `correction_not_identified` | the customer submitted a correction, and the primary holds one for that episode that does not say which submission it records (written before the ledger sealed the job id). Look the correction up by its episode id: as many corrections on the ledger as were submitted accounts for them |
| `EXTRA` | on the replica, gone from the primary: the wipe class |
| `PENDING` | younger than the SLA window; not a verdict. A row dated far ahead, or older than one held past the SLA, is `MISSING` instead |

`VERIFIED` Limits. The twin protects only rows shipped before the tamper; a row altered before its first sync matches honestly. Without a decryptor the comparison is of clear hashes only, so a row edited on the primary with `current_hash` left alone shows `MATCH` here (and a content hash mismatch in `verify_chain`).

`GAP` No tool shows the replica's decrypted copy of a row beside the primary's current row, so establishing what row N originally said needs the customer to decrypt it by hand. Nothing checks the replica's completeness before it is relied on, beyond the submission-record cross-check (the Availability entry in §10).

### 12.6 Who decides, what is recorded, when to resume

**Who decides.** `GAP` No role, approver or separation of duties exists in the repository; §8 records one named individual as the only documented human role. `VERIFIED` `SECURITY.md` routes a suspected software defect, such as the recompute disagreement in §12.4, to the maintainer through GitHub's private vulnerability reporting. The customer holds the twin's keys. The deployer must name, before go-live, who owns the decisions below; this runbook cannot. Those decisions are: whether the finding is a reportable incident (DEPLOYMENT.md step 5 treats a confirmed rewrite as one), whether to restore, and whether to retire a key.

**What is recorded.** `GAP` The ledger has no record kind for a verification run or an incident, and writing to a ledger under question is what §12.2 forbids. Nothing in the repository records that a verification ran, or its result. Until something does, keep outside the ledger: the §12.2 artifacts (verifier output, dump, anchor copy, export, detector or probe JSON, deployed commit), when writers were stopped and started, the §12.4 classification and its evidence, and who decided each point above.

**When to resume.** `VERIFIED` A violating row cannot be fixed or removed: the ledger is append-only and has no re-signing. On the same database every later `verify_ledger.py` run reports the same violations and exits 1, and `ledger_backup_verify.sh` fails on every backup of it. So there are two paths, and the decision owner chooses:

- **Resume on the existing ledger**, with the violations recorded as known. `GAP` No tool records a violation as acknowledged or compares a later run against a recorded list; every later run must be compared by hand, and the verifier is no longer a pass/fail gate for that database.
- **Restore** from the last backup whose `ledger_backup_verify.sh` run passed (DEPLOYMENT.md step 3). Rows written after that backup leave the primary; they remain in the preserved dump and, if shipped, in the twin. `GAP` No tool re-appends them. `DERIVED` A restored ledger reissues row ids the twin already holds with different hashes: the replica keeps its pre-restore rows at those ids, the detector reports `DIVERGE` on them, and the receiver refuses a delivery that would store a different row at an id it holds (`409`, taxonomy T-4). Until the next append rewrites the anchor, the restored chain has fewer rows than the anchor sealed and `verify_chain` reports `TRUNCATED`. DEPLOYMENT.md step 5 applies: restoring does not clear the finding.

`DERIVED` Before restarting writers: the §12.2 evidence is preserved and copied off the host; the verifier result for the database that will take writes is either clean or exactly the recorded list; the §12.4 classification is written down; if a key is suspected, it has moved to `..._KEYS_RETIRED` and a new current key is set (DEPLOYMENT.md, "Key rotation"), knowing the next start appends a marker for it; and the decision owner has signed off. Then start the services (`docker-compose up -d`, DEPLOYMENT.md) and run `verify_ledger.py` again to confirm nothing new appears.

### 12.7 Stated gaps

Each is something this procedure needs that the repository does not provide. None is filled in here.

1. No scheduled verification and no alert when one fails (§12.1).
2. No read-only or maintenance mode, and no inventory of ledger writers outside the compose profile (§12.2 step 1).
3. No named decision owner, approver, escalation path or separation of duties (§12.6).
4. No record of a verification run or an incident, in the ledger or anywhere else, and no prescribed store or retention for the evidence (§12.6).
5. No way to mark a violation as known, and no tool to compare a later run against a recorded list (§12.6).
6. No tool to rebuild a primary from the twin or to re-append rows lost to a restore; the §6 "rebuild from the twin" remedy has no tooling (§12.2 step 6, §12.6).
7. No tool to show the replica's decrypted copy of a row beside the primary's (§12.5).
8. A lone content hash mismatch cannot be classified as edit or corruption from the code (§12.4).
9. No notification path beyond `SECURITY.md` for software defects: no paging, contact list or customer notification step.
10. `verify_chain` catches a full wipe only through the head anchor: with no anchor configured, or with the anchor file removed as well, `verify_ledger.py` still reports an empty table as `OK` with zero entries (§12.1). Under `FORTRESS_ENV=production` the ledger refuses to start without `ICEBERG_LEDGER_ANCHOR_PATH`, so a production profile always has an anchor configured; removing the anchor file together with the rows is still not caught, and no off-host anchor exists.

---

**End of Document 8.**

`FACT` Grounded solely in the four source documents at repository state `68cadfb`, except §12, which was added on 2026-12-04 and is grounded in the live code at `7ff6d26`; the `entries` note in §12.1 and item 10 of §12.7 were revised the same day for the empty-table anchor check (`APPLY_history_sweep_round_3.md`, Step 2), and item 10 again for the production anchor requirement (`APPLY_ship_token_anchor_cassette_labels.md`, Step 2). No procedure has been invented, inferred from convention, or reconstructed. Sections marked `UNKNOWN` are empty because the source material is silent, and are listed rather than omitted so that the silence is visible.
