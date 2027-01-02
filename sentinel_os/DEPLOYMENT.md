# Deployment

## Required environment variables

| Variable | Default | Notes |
|---|---|---|
| `POSTGRES_HOST` | `localhost` | Ledger database host |
| `POSTGRES_PORT` | `5432` | |
| `POSTGRES_DB` | `iceberg` | |
| `POSTGRES_USER` | `iceberg` | The database **owner**. Read by `scripts/bootstrap_ledger.py` (see [Provisioning the ledger database](#provisioning-the-ledger-database)), and `scripts/ledger_backup_verify.sh`. The worker, the twin shipper, the cohort sweep and the other ledger commands never use it. |
| `POSTGRES_PASSWORD` | none | The owner's password, needed by the same two programs and by the database container. Never give it to the worker: with `FORTRESS_ENV=production` the ledger refuses to open in a process where it is set. Outside production, a program that passes an owner login to `PostgreSQLLedger` itself still sets the database up in-process (the tests do, and so does GSA-815). |
| `ICEBERG_LEDGER_RUNTIME_PASSWORD` | none (required) | Password of the restricted runtime role, the one login the worker, the human-review routes and the operator commands use. The role name comes from `ICEBERG_LEDGER_RUNTIME_USER`, which has no default in the ledger and is required (docker-compose sets `ledger_reader`; `scripts/verify_ledger.py` defaults to it). Nothing that opens the ledger starts without it |
| `ICEBERG_LEDGER_READONLY_USER` / `ICEBERG_LEDGER_READONLY_PASSWORD` | `ledger_readonly` / none | The read-only account: SELECT on the ledger and nothing else. `scripts/bootstrap_ledger.py` makes it when the password is set. **The twin shipper requires it** where `POSTGRES_HOST` is set, never falls back to another login, and refuses any login that could do more than read. Give the customer's detector this account too (`--feed-dsn`), not `ledger_reader`, which can add rows. |
| `FORTRESS_AUDIT_KEY` | unset | Secret that signs the `sage_k` audit log (`FORTRESS_AUDIT_LOG`). Unset → a random key held only by that process, with a warning, so the log cannot be verified after a restart. The literal `development-key` is a published value: warned about everywhere, refused in production. A record that cannot be written to `FORTRESS_AUDIT_LOG` raises `RuntimeError` and stops the cycle; it is never dropped silently. |
| `FORTRESS_ENV` | unset | **One of `production`, `staging`, `development`, `dev`, `test`, `testing`, `ci`, `local`, or unset.** Any other value (`Production`, `prod`) stops every program here that reads it, since it may be `production` misspelt. Set to exactly `production` to make `sage_k` refuse to import without a unique `FORTRESS_AUDIT_KEY`, `GsaUniversalAdapter` refuse to start without a GSA chain key, `api_key_auth` (imported by the ingress, `api_server_v2.py`) refuse to start without `ICEBERG_API_KEYS` instead of generating a development key, and the ledger (`PostgreSQLLedger`) refuse to start without `ICEBERG_LEDGER_ANCHOR_PATH` and refuse to start with either developer-only override set (`ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE`, `ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE`). The worker also refuses to start, and the ledger to record a decision, until a person has required [signed cases](#who-may-say-what-a-case-is). The Docker image sets it to `production`, and the compose file states it for the ingress and the worker. Any other program run from the image (an audit script, say) is a production profile too and needs the anchor path. |
| `GSA_CHAIN_KEY` | unset | Secret that HMAC-signs the `sage_k` GSA hash chain when no `chain_key` is passed to `GsaUniversalAdapter`. Unset outside production: the chain is unkeyed and a sender can forge it. Required in production. Use a distinct key per environment. |
| `CLAUDE_API_KEY` | unset | The governor's key, read by `sentinel_worker.py`. Without it the worker runs and every decision that needs a governor is recorded not approved (`No API client configured`). GSA-815's own governor client reads the same name. |
| `GOVERNOR_TIMEOUT_S` | `20` | The most one governor call may take, in total. Then the decision is recorded not approved. |
| `TWILIO_ACCOUNT_SID` / `TWILIO_API_KEY` / `TWILIO_API_SECRET` | unset | Twilio call-log ingestion moved to the **GSA-815** repo. |
| `ICEBERG_API_KEYS` | unset | Keys the ingress (`api_server_v2.py`) accepts, written `key:name,key:name`. Docker-compose refuses to start without it. Run bare with it unset, the ingress starts with authentication and rate limiting off and logs a warning, which is for development only. With `FORTRESS_ENV=production` and it unset, the ingress refuses to start. |
| `ICEBERG_REVIEWERS` | unset | The names in `ICEBERG_API_KEYS` whose key belongs to a person who reviews decisions, separated by commas. Such a key records human selections and submits nothing; every other key submits and reviews nothing. With `FORTRESS_ENV=production` and it unset, nobody can review over HTTP. A name that has no key stops the start. It separates keys, and does not show who held one. |
| `ICEBERG_REQUIRE_API_KEYS` | unset | Set to `true` in production. The ingress then refuses to start without `ICEBERG_API_KEYS` instead of running open. |
| `ICEBERG_LEDGER_ATTESTATION_KEY` | unset | Current signing key for the ledger `authorized_by` attestation and the head anchor. **Outside production, required**: attestation is enforced by default and the ledger refuses to start without it. **In production a ledger that writes refuses to start with it**: it signs through SIGNET. See below. |
| `ICEBERG_LEDGER_ATTESTATION_KEY_FILE` | unset | Path to a file holding the current key; used only when `ICEBERG_LEDGER_ATTESTATION_KEY` is unset. For file-projecting secret managers (Vault Agent, CSI driver, Docker secrets). |
| `ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS` / `..._PREVIOUS_FILE` | unset | Keys retired from signing but still fully trusted for verification (comma-separated, or one per line in the file). Where old keys live after a rotation. |
| `ICEBERG_LEDGER_ATTESTATION_KEYS_RETIRED` / `..._RETIRED_FILE` | unset | Keys the operator has deliberately stopped trusting (suspected compromise / policy sunset). Rows they signed verify as `retired_key`, which is a `verify_chain` violation only under enforcement. |
| `ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE` | unset | Dev-only. When truthy, attestation is not enforced: the ledger starts without a key, accountable claims are written unsigned, no `attestation_policy` marker is appended, and a loud warning is printed at startup. With `FORTRESS_ENV=production` the ledger refuses to start with it set, and the attestation check ignores it. |
| `ICEBERG_LEDGER_REQUIRE_ATTESTATION` | (on) | Kept for compatibility. Enforcement is on by default: an unsigned `authorized_by` claim is refused, the ledger refuses to start without a signing key, a `retired_key` row is a `verify_chain` violation. A falsy value is ignored (with a warning); only the override above switches enforcement off. |
| `ICEBERG_LEDGER_SIGNET_REGISTRY` / `ICEBERG_LEDGER_SIGNET_ROOT_KEY` | unset | SIGNET's signed registry file, and the root public key (64 hex) it is checked with. Enough to check rows SIGNET signed; cannot sign. Get the root key apart from the file. See "Signing through SIGNET". |
| `ICEBERG_LEDGER_SIGNET_SOCKET` / `ICEBERG_LEDGER_SIGNET_UID` | unset | Writers only. SIGNET's socket, and the account number it runs as. Setting the socket turns signing through SIGNET on, and `ICEBERG_LEDGER_ATTESTATION_KEY` must then be gone. |
| `ICEBERG_LEDGER_SIGNET_MIN_VERSION` | `1`; required with `FORTRESS_ENV=production` | Refuse a registry older than this version. **Raise it every time a registry is published, in production.** There, nothing that reads the registry starts while this is unset. That it is the newest version is not checked: nothing here can know. Without it, whoever can replace the file can put back one from before a key was revoked. A running process remembers the newest version it has read; a restarted one does not. |
| `ICEBERG_LEDGER_SIGNET_ROW_PURPOSE` / `ICEBERG_LEDGER_SIGNET_HEAD_PURPOSE` | `sentinel-ledger-row` / `sentinel-ledger-head` | Only for a registry that serves several ledgers. The purpose for what a person did has no variable: it is found by its label. |
| `ICEBERG_LEDGER_ANCHOR_PATH` | unset | Where the ledger seals its head hash and row count after every append (TACK Layer 5). Outside the database, on a path the ledger service cannot reach; the compose profile mounts it on the worker only. Verified writable at boot when set. The writer compares the file with the ledger at every start and before every new seal; when they disagree it leaves the file alone and stops (see "When the ledger and its anchor disagree"). One path per ledger: never point two environments at the same file. **Required** when `FORTRESS_ENV=production`: the ledger refuses to start without it, because with no anchor an emptied ledger verifies OK. Deleting the rows and the anchor file together is still not caught; that needs an anchor kept off the host. |
| `TWIN_CUSTOMER_KEYS_FILE` | unset | Path to a JSON object that maps each twin replica id to its customer's Ed25519 public key (base64). Only ids listed here can register with the twin receiver. Unset, missing, unreadable or malformed means every registration is refused. Reread on every registration, so adding a customer needs no restart. |
| `TWIN_RECEIVER_REGISTRATION_SECRET` | unset | Operator secret sent as a Bearer token on `POST /replica/{id}/register`. Unset refuses every registration with 503; a wrong token gets 401. Generate a long random value (for example `openssl rand -hex 32`) and keep it out of source control. |
| `INGRESS_HOST` / `INGRESS_PORT` / `INGRESS_WORKERS` | `0.0.0.0` / `8000` / `1` | Where the ingress listens, and how many worker processes serve it. |
| `INGRESS_MAX_BODY_BYTES` | `262144` | Largest request body the ingress accepts. |
| `INGRESS_RETRY_AFTER_SECONDS` | `5` | The `Retry-After` value sent with a refusal that asks the caller to try again. |
| `SSL_CERTFILE` / `SSL_KEYFILE` | unset | Paths to a certificate and key. Set both to serve the ingress over HTTPS; otherwise it serves plain HTTP. |
| `ICEBERG_RATE_LIMIT_MAX` / `ICEBERG_RATE_LIMIT_WINDOW_SECONDS` | `60` / `60` | How many failed authentication attempts one connecting IP gets per window (`api_key_auth.py`). |
| `RATE_LIMIT_REQUESTS_PER_MINUTE` / `RATE_LIMIT_BURST_CAPACITY` | `100` / `20` | Per-caller token bucket in `rate_limiter_v2.py`. Attached only when API keys are configured, because it buckets by the validated caller. |
| `RATE_LIMIT_BUCKET_TTL_SECONDS` | `300` | How long an idle bucket is kept in Redis. |
| `RATE_LIMIT_REDIS_URL` / `RATE_LIMIT_NAMESPACE` | `TRANSMISSION_REDIS_URL`, then `redis://localhost:6379/0` / `rl` | Where the rate-limit buckets live. |
| `TRANSMISSION_REDIS_URL` | `redis://localhost:6379/0` | Redis for the transmission queue (ingress and worker). |
| `TRANSMISSION_NAMESPACE` | `sq:<queue id>` | Key prefix for the queue. |
| `SENTINEL_QUEUE_ID` | `v12` | Queue id. The worker also accepts `SENTINEL_QUEUE_NAME` as an explicit override. |
| `SENTINEL_CASSETTE` | `mortgage` | The rule pack the worker governs with (`cassettes/<name>_cassette.py`). One per worker, each on its own queue. |
| `SENTINEL_REGULATORY_LENS` | the cassette's own | The lens that checks each decision. `none` turns it off, for mortgage that is the Regulation B checks. The worker refuses `none` for a cassette that must record every case. |
| `SENTINEL_PRECEDENT_RULEBOOK` / `SENTINEL_PRECEDENT_ROSTER` | unset | The Binding Precedent lens's declared rules and its reviewers. Set both or neither. |
| `SENTINEL_HERALD_KEYS`, `SENTINEL_HERALD_FACTORS`, `SENTINEL_AI_REVIEW_FIELDS`, `SENTINEL_AI_REVIEW_ON_CONCERN` | unset | The HERALD and UAI-2 connections, each off until set. See [`docs/CONNECTIONS.md`](../docs/CONNECTIONS.md). |
| `SENTINEL_EPISTEMIC_MODE` | `record` | What a flag on the governor's own reasoning does: `record` only records it, `terminal` and `strict` refuse. With `FORTRESS_ENV=production` the ledger refuses to start on any other value; elsewhere it is logged as a warning and means `record`. Unset means `record` everywhere. The mode is sealed on each decision. |
| `SENTINEL_REPORT_SIGNING_KEY` / `SENTINEL_REPORT_SIGNING_KEY_FILE` | unset | Signs the fair lending report (`fair_lending_test.py`). Unset, the report says it is unsigned. |
| `SENTINEL_TRANSMISSION_QUEUE_CAPACITY` | `10000` | Queue size at which the ingress delay reaches its 2 second maximum. `0` turns the delay off. |
| `TWIN_TARGETS_FILE` | `twin_targets.json` (in the shipper's working directory) | Routing table the twin shipper reads: one target per replica site. COMPLIANCE.md describes the twin as off by default. |
| `SENTINEL_REDIS_URL` | `redis://localhost:6379/0` | Redis used by the twin shipper and sync worker. |
| `TWIN_RECEIVER_DSN` / `TWIN_RECEIVER_PORT` / `TWIN_RECEIVER_SITE` | `dbname=twin_replica_a` / `8300` / `site-a` | Settings for `twin_receiver.py`, the customer-side replica. |
| `TWIN_CUSTODIAN_HOME` / `TWIN_CUSTODIAN_PORT` | `~/custodian` / `8400` | Settings for `twin_custodian.py`. |
| `TWIN_CUSTODIAN_ENROLLMENT_FILE` | `enrolled_keys.json` in `TWIN_CUSTODIAN_HOME` | The custodian operator's list of the customer key approved for each replica (JSON, replica id to public key), mode 0600, owned by the custodian account. Without it, no key can be registered. The operator adds a key only after the customer confirms its fingerprint through a second channel. The custodian must be run by a party separate from Sentinel. |
| `TWIN_CUSTODIAN_OPERATOR_SECRET` | unset | Lets the custodian's operator revoke a lost or stolen customer key (`POST /revoke-key`). Unset, only a key's own signature can revoke it. |
| (schedule) `scripts/record_custodian_checkpoint.py` | not scheduled | Keeps a copy of one signed custodian checkpoint (`GET /checkpoint`) in the customer's twin custody log (`--into twin`, run by the customer) or on Sentinel's ledger (`--into ledger --by NAME`, run by Sentinel's operator). Run it on a schedule from both sides, for example hourly; the probe holds the custodian's log to every copy, and with `--checkpoint-max-age` treats a gap longer than that as a finding. Both sides pass the custodian log key recorded at setup (`--custodian-log-key`), never one read from the custodian at the time. Nothing in this repository schedules it. |
| (setup, and each key rotation) `scripts/record_key_declaration.py` | not run | Keeps the customer's own declaration of its signing keys (every key it authorized for the replica, and which it retired) in its twin custody log, signed with a declaration key the customer keeps offline and uses for nothing else. The customer records the declaration key's public half at setup and gives it to the probe (`twin_probe.py --declaration-key`). Run it at setup, then around each rotation: declare the new key, rotate at the custodian, declare the old one retired. A production probe run (`FORTRESS_ENV=production` or `--production`) is not conformant without it. |
| `TWIN_SYNC_TIMEOUT` | the sync worker's `--timeout` | Network timeout, in seconds, for the twin sync worker. |
| `SENTINEL_TWIN_REPLICA_ID` / `SENTINEL_TWIN_RECEIVER_URL` / `SENTINEL_TWIN_SHIP_TOKEN` | unset | When all three are set, the worker's regulatory deck reports to the twin receiver. `SENTINEL_TWIN_SHIP_TOKEN` is also the default ship token for `obligation_sweep.py` and `obligation_supersession.py`. The older name `SENTINEL_SHIP_TOKEN` is still read when `SENTINEL_TWIN_SHIP_TOKEN` is unset; both set to different values refuses to start. |
| `SEALED_CHANNEL_RUNTIME_USER` / `SEALED_CHANNEL_RUNTIME_PASSWORD` | unset (user required) | The account `obligation_sweep.py` opens the sealed demographic channel as (`sealed_channel_writer`). It can add and read estimates and nothing else. `scripts/bootstrap_ledger.py` makes the table and the account when the password is set. The channel refuses to start without a user, with an account that can do more, or, with `FORTRESS_ENV=production`, where the owner's password is passed or set. |
| `SENTINEL_BISG_RESEARCH_MODE` | `false` | Set to `true` to turn on BISG race and ethnicity estimation in the cohort sweep. It is an estimate, not ground truth. |
| `CENSUS_API_KEY` | unset | Census API key the BISG estimator needs for live race tables. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | unset | Collector URL for OpenTelemetry traces. Tracing stays off when unset. |

## TLS certificates

`certs/` is gitignored on purpose: private keys should never be committed.
Generate your own before running the TLS-dependent tests or serving HTTPS:

```
mkdir -p certs
openssl req -x509 -newkey rsa:2048 -nodes \
  -keyout certs/key.pem -out certs/cert.pem \
  -days 365 -subj "/CN=your-domain"
```

(CI generates an ephemeral cert automatically; see `.github/workflows/tests.yml`.)

**Note on git history:** a self-signed dev cert/key pair (`certs/cert.pem`,
`certs/key.pem`, generic `CN=localhost` subject) was committed in an early
commit before `certs/` was gitignored. The private key was removed from the
repository history on 2026-10-21 by a history rewrite. Clones or forks made
before that date may still contain it. The cert is a throwaway self-signed
placeholder, never used for any real deployment. If you ever *did* use that
specific keypair for something real, treat it as compromised and regenerate;
otherwise no action needed.

## Ledger `authorized_by` attestation

The ledger's `authorized_by` field records who a decision or ledger action is
attributed to. Without a key it is an unverified string. Configure
`ICEBERG_LEDGER_ATTESTATION_KEY` and every writer signs the claim with
HMAC-SHA256; a verifier with the same key then confirms the row was written by
a key holder and that the claim is unchanged. It does **not** prove the named
party authorized anything: it is one shared key, and a leaked key forges
signatures. See `governance/authorized_by_attestation.py`.

**This key is for development and for ledgers that were signed with it.** With
`FORTRESS_ENV=production` a ledger that writes starts only when it signs
[through SIGNET](#signing-through-signet-required-in-production).

- **Generate:** `openssl rand -hex 32`. One system of record, never committed,
  a **distinct key per environment** (a leaked staging key must not forge
  production rows).
- **Deliver it** either as `ICEBERG_LEDGER_ATTESTATION_KEY` directly, or, for
  Vault Agent / the Secrets Store CSI driver / Docker secrets, which project a
  secret as a file, mount the file and set
  `ICEBERG_LEDGER_ATTESTATION_KEY_FILE` to its path (env var wins if both are
  set; a set-but-unreadable file path is a hard error, never silently "no
  key"). The key is re-read on every write/verify, so rewriting the file
  rotates it with no restart.
- **Enforcement is the default:** an unsigned `authorized_by` claim is a
  hard failure, the ledger refuses to start without a signing key, and at
  boot it appends an `attestation_policy` marker to the chain naming the
  key's fingerprint, from which row forward an unsigned claim is
  `UNATTESTED`. The only way off is `ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE=1`,
  which warns loudly at startup and is for a developer's machine only; a `FORTRESS_ENV=production` ledger refuses to start with it set.
- **Receipts and the anchor:** since TACK Layer 5 a decision's signature
  (`abv3.<keyfp>.<digest>`) covers the row's content, the row carries the
  CNS digest of what it judged. The worker puts its service name
  (`sentinel_worker:<domain>`, a program and not a person) on every decision so
  that each one is signed, and at its first start writes one
  `decision_attestation` row: from there on a decision with no name or no
  signature is `UNATTESTED`. Decisions written earlier are left as they are.
  The ledger does the same for cassette bindings: it signs each one, and its
  first `bind_cassette_version` call writes one `binding_attestation` row.
  The records a contract or disclosure conclusion is read from (data arrived,
  left, was approved to leave or was deleted, and what a lens disclosed) are
  signed over their content as well, from the `evidence_attestation` row every
  writer makes sure of at its start.
  So is a contract approval, supersession, human selection or other row whose
  writer always names someone, when it names no one after the
  `attestation_policy` marker.
  Almost every row now depends on the signing key: keep old keys in
  `ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS`, or every decision they signed
  reports `unknown_key`. `ICEBERG_LEDGER_ANCHOR_PATH` seals the
  chain head after every append. `tools/verify_receipts.py` verifies an
  export offline; see `docs/delivery-records/APPLY_verdict_receipts.md`.

### Key rotation

Every v2 or v3 signature carries a 16-hex fingerprint of the key that made it
(`authorized_by_sig` looks like `abv2.<keyfp>.<digest>` or `abv3.<keyfp>.<digest>`). Verification holds a
set of keys and matches each row to the one that signed it, so a rotation does
not make old rows read as forged.

Three roles, each with an env var and a `_FILE` variant:

| role | var | a matching row verifies as | `verify_chain` |
|---|---|---|---|
| **current**: signs new rows | `ICEBERG_LEDGER_ATTESTATION_KEY` | `ok` | none |
| **previous**: retired from signing, still trusted | `ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS` | `ok` | none |
| **retired**: deliberately distrusted, still recognised | `ICEBERG_LEDGER_ATTESTATION_KEYS_RETIRED` | `retired_key` | violation **only under enforcement** |
| *(none of the above)* | n/a | `unknown_key` | violation **always, un-overridable** |

**Runbook:**

1. Generate key B (`openssl rand -hex 32`), add it to the secret store.
2. Append the current key A to `ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS`
   (keep anything already there).
3. Set `ICEBERG_LEDGER_ATTESTATION_KEY` = B. Roll the fleet.

   > **Do step 2 before step 3, and let it propagate.** If B becomes the
   > signing key while A is not yet in `..._KEYS_PREVIOUS` anywhere,
   > verification stops recognising A: every pre-rotation row reports
   > `unknown_key`. That is not fatal: `scripts/verify_ledger.py` runs in
   > tolerant mode and *reports* violations rather than crashing, but it
   > lights up the entire back-catalogue until A is restored to the list. During a rolling deploy, instances that have B as
   > current and A in `..._KEYS_PREVIOUS` verify cleanly; the danger window is
   > only if step 3 lands before step 2.

4. Confirm every writer has moved:
   ```sql
   SELECT split_part(authorized_by_sig,'.',2) AS keyfp, count(*), max(timestamp)
   FROM ledger_entries
   WHERE authorized_by_sig LIKE 'abv%'
   GROUP BY 1;
   ```
   `abv%` covers both envelope versions on a ledger: `abv3`, which every named
   row gets now, and `abv2`, which versions before January 2027 put on most
   kinds other than decisions. Matching only `abv2.%` would miss every new row.
   Once no rows with A's fingerprint appear after the cutover instant, the
   rotation is complete.
5. **Leave A in `..._PREVIOUS` indefinitely.** Keys are tiny; retaining them
   keeps all of history verifiable. Only if A is believed *compromised*, move
   it to `ICEBERG_LEDGER_ATTESTATION_KEYS_RETIRED`; its rows then light up as
   `retired_key`, flagging exactly the history a leaked key could have forged.
   Programs that act on rows go on using what A signed before B's first row,
   and nothing it signed after. Under `..._KEYS_PREVIOUS` they use both, so a
   key somebody else may hold belongs in `..._KEYS_RETIRED`.
6. **Never go back to A.** Its new rows could not be told from those of
   whoever kept a copy. Make a new key each time.

**Retiring a key entirely** (removing it from both lists) makes the rows it
signed `unknown_key`, which `verify_chain` fails unconditionally. That is a
deliberate governance decision to stop being able to verify that slice of
history; a conservative deployment never does it.

There is no per-row re-signing: the ledger is append-only and the immutability
triggers forbid rewriting a row.

## Local / single-machine

```
docker compose up -d
```

`docker-compose.yml` is the governed-lane stack for this kernel: `ledger`
(Postgres) + `redis` + `ingress` (`api_server_v2.py`) + `signet` (the signer)
+ `worker` (`sentinel_worker.py` → `GovernanceHarness`). Before the first start
it needs two one-off commands, [`signet-setup`](#with-the-compose-file) and
[`ledger-bootstrap`](#provisioning-the-ledger-database), and the worker waits for
a third, which [requires signed cases](#who-may-say-what-a-case-is).

### Upgrading to 1.2.0: new cassette and lens labels

The code hash now covers the governor, the harness and the issue count, so it
moved for every cassette and every lens. The three shipped cassettes and the
Reg B lens carry new labels and bind themselves at the first start; nothing
already on the ledger is rewritten, and an older build can still load the old
labels. **A cassette or lens of your own needs a new version label before the
upgrade**, or a ledger that already holds its old one refuses it at start
("binding conflict"). For a Binding Precedent lens the version is part of what
names its pool of earlier decisions, so a new version starts an empty pool. From
now on every edit to a covered file needs a new label for all of them.

Upgrade whoever checks the ledger before the worker. The two new row kinds
(`decision_attestation`, written at the worker's first start, and
`anchor_reseal`) read as altered to the older `verify_ledger.py`,
`verify_receipts.py` and `twin_detector.py`, a customer's copy included. The
whole list is in `docs/delivery-records/APPLY_ledger_and_worker_hardening.md`.

### Upgrading to signed cassette bindings

The first start writes one row of a new kind, `binding_attestation`. As above,
upgrade whoever checks the ledger first, a customer's `twin_custody.py` and
`canonical_fields.py` included, or that row reads as altered. Stop every older
worker before starting a new one: a binding an older one writes after the row
is `UNATTESTED` and is not counted. No version label changes.

A start that stops with "binding conflict" and "signed by a key this ledger
does not hold" means one of two things. If the key was yours, list it in
`..._KEYS_PREVIOUS` or `..._KEYS_RETIRED`. If it never was, somebody who may
insert rows added the binding: keep the row as evidence, find out who, and give
the cassette a new version label. The log line `SECURITY: cassette binding N ...
was not written by this ledger` reports a forged binding the ledger passed over.

### Upgrading to signed contract, deletion and disclosure records

In this order:

1. **Whoever checks the ledger upgrades first.** A customer replaces
   `twin_custody.py`, `canonical_fields.py` and `twin_detector.py` together. The
   first start writes one row of a new kind, `evidence_attestation`, which older
   copies report as altered.
2. **Stop every older worker**, and any job that records contract events. Such a
   record written by an older version after that row is `UNATTESTED` and no
   report counts it.
3. **Set `ICEBERG_LEDGER_READONLY_PASSWORD`, then run the bootstrap.** The new
   version does not start until it has run: the runtime account loses the right
   to choose a row's number or its time. The password also makes the read-only account.
4. Start the worker. Give the twin shipper the two `..._READONLY_...` variables
   and take the runtime password away from it. Give the customer the read-only
   account for `--feed-dsn`.

A caller that names no one still works: the row then names
`sentinel_os:record_<kind>`, which is a program and not a person.

The log line `SECURITY: contract_deletion row N is not counted (...)` means that
somebody added a record this ledger did not write, or that its key is missing
from `..._KEYS_PREVIOUS`. A key that is retired or dropped makes the real deletions
and approvals it signed stop counting too, so reports read `overdue`. Keep the row, find out who, and expect `verify_chain`
to report it for good. If a forged revocation stops an approval, record a new
approval under a new id.

**Going back.** No stored row changes. The version before this one checks its own
form of the grant, so run that version's bootstrap before starting it.

### Upgrading a cohort sweep that used the owner password

Only for a deployment that runs `obligation_sweep.py`. It used to take the
owner's login and make its own table at each run. Now:

1. Set `SEALED_CHANNEL_RUNTIME_PASSWORD` to a value no other account uses, and
   run the bootstrap. Estimates already recorded stay.
2. Give the job `SEALED_CHANNEL_RUNTIME_USER=sealed_channel_writer` and that
   password, and a `--ledger-dsn` with the read-only account.
3. Take `POSTGRES_USER` and `POSTGRES_PASSWORD` away from the job, then change
   the owner's password: the job held it.

`--sealed-channel-user` and `--sealed-channel-password` now mean the restricted
account. A job that still passes the owner's there is refused. To go back, run
the older version: it sets the table up again with the owner's login.

### The queue

A `202` from the ingress means the job is in the queue, and until the ledger has
its row the queue is the only place it exists. Everything about it lives in
Redis: the waiting jobs, the leases on claimed ones, and the dead-letter list.
The compose file therefore runs Redis with its append-only file on the
`queue_data` volume, flushed on every write, so a Redis restart brings all of it
back. Run your own Redis the same way (`appendonly yes`, `appendfsync always`, a
persistent disk, and no eviction policy).

What is still lost: every job not yet on the ledger, when that volume is lost or
the queue is wiped. Nothing on the ledger records that they were accepted. A
status lookup for such a job answers "not found" (as it also does for a finished
job once the queue has forgotten it, one day by default), and the submitter has to
send it again. A resend of a case that was in fact decided is recognised as a
duplicate, so when in doubt resend. Submitters should keep their own list of
accepted ids; it is also the submission record `twin_detector.py` reads.

An upgrade from a compose file without the volume starts with an empty queue: let
the worker drain it first.

The IVR / Iceberg application (the standalone simulator, the resilient API
server (`api_server_resilient.py`), `docker-compose-prod.yml`, and the `k8s/`
manifests) moved to the **GSA-815** repo. Deploy that lane from there; it
runs on this kernel.

## Kubernetes

The `k8s/` manifests (a single `iceberg` Deployment running
`api_server_resilient.py`) moved to the **GSA-815** repo with the rest of the
IVR lane. This kernel has no k8s manifests of its own; the governed lane is
`docker-compose.yml` only.

A `Deploy/k8s/` + `Deploy/argocd/` tree was removed 2026-09-03: five files that
were internally consistent with each other but not with any current code
(wrong image and port, deployed RL/sim workers for `Engines/` modules that no
longer exist, an `argocd/application.yaml` that wasn't a valid `Application`
resource). If you need a k8s target for the kernel, write it against the
current `docker-compose.yml` services rather than resurrecting that tree from
git history.

## Database

The ledger expects a reachable PostgreSQL instance matching the `POSTGRES_*`
variables above. CI installs PostgreSQL natively on the runner (so
`test_twin_live.py` can use Unix-socket peer auth; see
`.github/workflows/tests.yml`); that is a test setup, not a production one.

### Provisioning the ledger database

Three logins to the ledger, three jobs:

- **The owner** creates the table, the append-only triggers and the restricted
  account. It can also undo all of them, so it is used for that and nothing else.
- **The runtime account** (`ICEBERG_LEDGER_RUNTIME_USER`, `ledger_reader` in
  docker-compose) reads and adds rows. The worker holds only this one.
- **The read-only account** (`ICEBERG_LEDGER_READONLY_USER`, `ledger_readonly`)
  reads, and cannot add a row. The twin shipper and the customer's detector use
  it. The bootstrap makes it when `ICEBERG_LEDGER_READONLY_PASSWORD` is set.

A fourth, `sealed_channel_writer`, reaches the sealed demographic table and not
the ledger. Only a deployment that runs `obligation_sweep.py` needs it, and the
bootstrap makes it when `SEALED_CHANNEL_RUNTIME_PASSWORD` is set.

A person, or a deploy pipeline, provisions once. Nothing does it for you:

```bash
docker compose run --rm ledger-bootstrap     # the compose file
python3 scripts/bootstrap_ledger.py          # anywhere else; see its header for the variables
docker compose up -d
```

Use `--rm`: without it the finished container stays on the host with the owner
password in its settings. The command changes only what is missing, so it is safe
to run again, and prints a JSON record of who ran it and what it changed. Keep
that with your deployment records. It writes no ledger row and signs nothing.

Run it **before the first start, before the first start of a new version, after a
restore, and to change the runtime password** (set the new value, run it, restart
the workers). A worker that finds the database not ready stops and names what is
missing and this section. It holds no right to fix it.

Keep the owner password out of the worker's reach: not in its environment, its
image, or a file it can open. In production the ledger checks its own environment
for `POSTGRES_PASSWORD` and refuses. It cannot see a copy kept somewhere else.

**What this stops.** Someone who takes over the worker can no longer change or
delete a row, switch the triggers off, or change what the runtime account may do.
**What it does not stop.** They can still add false rows, have SIGNET sign them,
and write the anchor file. And nobody who is the database owner, or who
administers the database's host or Docker on it, is held back at all. See
`docs/architecture/OUTSTANDING_SEPARATE_SIGNER_v1.md`.

#### Upgrading a deployment whose worker held the owner password

1. Stop the worker (`docker compose stop worker`), and the ingress if it has
   ledger credentials. Jobs wait in the queue.
2. Run `python3 scripts/verify_ledger.py` with the old version, and take a backup.
3. Install the new version and rebuild the images. An image built earlier with a
   `.env` beside the Dockerfile **has that file inside it**, owner password and
   signing key included, and the ingress runs the same image. Delete those images
   and containers, in registries too, and replace every secret that was in the
   file. Changing the signing key has its own steps (see the key rows above). Take `POSTGRES_USER` and `POSTGRES_PASSWORD` out of
   the worker's environment, and out of the environment of anything else that opens
   the ledger.
4. **Change the owner password.** The old worker held it, so treat it as known:
   `docker compose exec ledger psql -U iceberg -d iceberg_ledger -c '\password'`,
   then set `POSTGRES_PASSWORD` to the same value. Editing `.env` alone does not
   change it on a database that already exists.
5. Run the bootstrap with a new `ICEBERG_LEDGER_RUNTIME_PASSWORD`, then **read the
   `review` list it prints**: other superusers, extra triggers, functions that run
   with their owner's rights. It lists them and does not judge or remove them. An
   intruder who had the old worker could have left one, and it would outlive this
   upgrade. If you suspect one did, compare the ledger with the customer's twin and
   restore into a new database server instead.
6. Start the worker, then run `scripts/verify_ledger.py`.

If you never changed the anchor volume's owner by hand, the worker in the older
compose file could not write its anchor and never started. The image now creates
that directory for its own user, which fixes a new or still-empty volume. For a
volume that already has files in it, check they belong to user 1000.

**Going back.** The old version starts on a bootstrapped database: nothing was
removed or renamed. It needs the owner password in the worker again, which gives
back the weakness this closes. Stop the worker, restore the old image and compose
file, set both variables, start.

### What the ledger checks at every start

At every start the ledger proves its append-only protection from the
database's own records, and refuses to start, naming the fact that failed, when:

- one of the four triggers (no update, no delete, no truncate, and no row that
  does not link to the newest one) is missing from the ledger table in the
  `public` schema, switched off, made conditional, or no longer runs the function
  text shipped in `ledger_immutability.sql`, or the session is in replication mode
  (which skips ordinary triggers). The bootstrap installs an absent trigger; one
  that is present but altered is refused there too, never repaired silently.
- the connected runtime role holds more than read and add on the ledger table,
  directly or through any role it can act as: ownership of the table, the schema
  or a trigger function, `CREATEROLE`, `REPLICATION`, the server's file and program
  roles, the right to create objects in the ledger's schema, or an update, delete,
  truncate or trigger right.
- the table, a column, an index or a grant this version needs is not there.

`verify_chain()` makes the same checks and reports `Ledger: UNLOCKED (...)`, and
`scripts/verify_ledger.py` opens such a ledger, read-only, so that it can report it.
A database restored with its triggers off is refused until they are back on. The
checks run at start-up and at audit time, not between: triggers switched off and
on again while the ledger runs are not seen by them.

### Backups

The ledger is the record. Back the database up on the schedule your retention
obligations require, encrypted at rest, with the backup-encryption key held
separately from whoever administers the database (an auditor will ask; see
`AUDIT_PLAYBOOK.md` section 5).

A backup you have not restored is not a backup, and for a hash-chained ledger
"it restored" is not enough: the chain has to still verify. Run the drill:

```
scripts/ledger_backup_verify.sh  [OUTFILE]
```

It needs both `POSTGRES_PASSWORD` and `ICEBERG_LEDGER_RUNTIME_PASSWORD` and checks
for them before dumping anything, so it is a job for an administrator's machine, not
the worker's. It `pg_dump`s the ledger, restores into a throwaway database, runs the
bootstrap there, runs `scripts/verify_ledger.py` (a thin CLI over `PostgreSQLLedger.verify_chain()`)
against the restored copy, and drops the throwaway database. Exit 0 means the
dump restores and its chain verifies clean. Wire it into the job that ships
backups offsite, so a bad backup fails loudly instead of sitting unnoticed
until you need it.

`scripts/verify_ledger.py` also runs standalone against any database
(`--db NAME`, or `POSTGRES_*` env); the same check an auditor runs.

### Ledger integrity incidents

If `verify_chain()` / `verify_ledger.py` reports a violation:

1. **Do not write to the ledger.** Snapshot the database immediately (a plain
   `pg_dump`) so the current state is preserved for investigation.
2. **Read the violation.** `Entry N: content hash mismatch (stored=…,
   recomputed=…)` means row N's stored `current_hash` no longer matches a
   recomputation of its contents: an in-place edit, corruption, or a restore
   from a tampered source. `Entry N: chain broken (prev_hash mismatch)` means
   the chain link at N is broken: a row was inserted, deleted, or reordered.
   `Entry N: authorized_by …` means the keyed attestation on that row's
   attribution string doesn't check out (see "Ledger `authorized_by`
   attestation" above).
3. **Distinguish accident from action.** A single mismatch with a plausible
   cause (disk error, a botched migration) is likely corruption, so restore from
   the last backup whose `ledger_backup_verify.sh` run passed. A *clean* full
   chain that simply disagrees with an external record is the harder case:
   `AUDIT_PLAYBOOK.md` (H3/H5) shows an operator with database superuser access
   can disable the immutability triggers and produce a fully self-consistent
   rewrite. `verify_chain()` cannot tell you that happened.
4. **Cross-check the twin.** If a twin replica is configured, compare its
   independently-held chain head and per-decision receipts against the primary.
   Divergence there is the signal `verify_chain()` alone cannot give you. This
   is the whole reason the twin exists.
5. **Restoring does not clear the finding.** A clean `verify_chain()` after a
   restore proves the backup is internally consistent, not that it was never
   tampered before the dump. Treat a confirmed rewrite as a reportable incident,
   not a footnote.

### Failing over to a standby database

A standby that was behind the primary when it is promoted holds a shorter
chain. Every row it has is valid, so the chain check passes on its own and the
missing rows go unnoticed. Only the head anchor remembers how far the primary
got. In a test on a streaming standby that missed the primary's last 6 rows,
`verify_ledger.py` reported `TRUNCATED (the chain holds 18 row(s) but the
anchor sealed 24; 6 row(s) are missing from the tail)` with the primary's anchor
and `verify_chain OK` without it.

1. **Keep the anchor where it survives losing the primary machine.** An anchor
   that lives only on the primary host's disk is lost with it, and then a lagging
   failover verifies clean. Copy it off the host, or keep it on storage the
   standby's side can read (see `ICEBERG_LEDGER_ANCHOR_PATH` above).
2. **Put the copied anchor in place before starting the new writer.** The writer
   does not start on a ledger that holds rows when there is no anchor, or when
   the anchor sealed more than the ledger holds (see "Copy the head anchor
   before anything else" in the operations runbook). With every row present and
   the anchor in place it starts and goes on as usual.
3. **Verify the promoted database against the old anchor before it takes
   traffic.** A `TRUNCATED` result names how many tail rows never reached the
   standby. Those decisions are not in this ledger; look for them on the old
   primary's disk and in the twin replica before deciding they are gone. To go
   on without them, a person accepts the shorter chain, as below.
4. **Consider synchronous replication if losing a decision is not acceptable.**
   The anchor detects the loss; it does not prevent it. Synchronous
   replication is a Postgres setting and was not tested here.

### When the ledger and its anchor disagree

The writer checks that the hash the anchor sealed is still at the position it
sealed, at every start and before every new seal. When it is not, or the anchor
is missing, unreadable, or signed by a key it does not hold, the writer raises
`LedgerAnchorError`, leaves the anchor file exactly as it was, and the worker
ends. A row being written at that moment is already saved; the error names it.
The usual causes that are not tampering: a standby that was behind, a restored
backup, an old copy of the anchor, two environments sharing one anchor path, or
a key rotation where the old key is not yet in
`ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS`.

1. Keep the writers stopped, copy the anchor file, and run
   `scripts/verify_ledger.py`.
2. Fix the cause where there is one: the right anchor, the missing rows, the key.
3. If a person has looked and decides to go on as it is:

   ```
   python3 scripts/accept_and_reseal_anchor.py --show
   python3 scripts/accept_and_reseal_anchor.py --by "ops:<name>" --reason "<why>"
   ```

   This writes an `anchor_reseal` row naming who accepted it and why, with what
   the old anchor sealed and how many rows the ledger held, keeps the old anchor
   as a dated copy next to the new one, and seals the chain from there.
   `scripts/verify_ledger.py` prints a `RESEALED` line for it from then on.
   Deleting the anchor file instead does not work: the writer refuses that too.

An existing ledger given an anchor location for the first time needs step 3 once.
A brand-new, empty ledger does not.

Before upgrading to a version that has this check, run `scripts/verify_ledger.py`
on the real ledger with its anchor and keep a copy of the anchor file: if the two
already disagree, the first start after the upgrade stops the worker.

**What it does not cover.** Rows added by a program that does not hold the anchor
path are checked by nothing until the writer's next seal takes them in. And the
writer holds the key that signs the anchor, so it does not guard against a
compromised writer.

### Growth

The ledger is append-only and never shrinks: one row per governed decision,
plus one `cassette_binding` row per distinct cassette version. There is no
automatic partitioning or archival of old entries yet; for high-volume
deployments, plan table partitioning by time or `id` range before the table
gets large enough that `verify_chain()` (a full-table recomputation) becomes
slow.

## Signing through SIGNET (required in production)

With a shared key the writer holds the key that signs the ledger, so whoever takes the writer over can sign as it, and so
can everybody who was given the key to check with. SIGNET
(https://github.com/wking53214/SIGNET) is a separate program that holds the key instead and keeps its own log of every
signature. `governance/signet_attestation.py` is the connection.

With `FORTRESS_ENV=production`, which the image and the compose file set, a ledger that writes refuses to start any other
way. A process that only reads may still hold an old shared key, to check a ledger that was signed with one.

### With the compose file

Once, before the first start. Choose the ledger's name with care: it is in every signature and cannot change later.

1. `docker compose run --rm signet-setup --ledger <name>` makes the keys and the registry, and prints two settings. Put
   both in `.env`. It is safe to run again.
2. Take the **root key** away. It says which keys are to be believed, and SIGNET does not need it to sign. Copy it to two
   offline places, compare each copy with the original, and only then delete it here:

       docker compose run --rm -T --entrypoint cat signet-setup /var/lib/signet-root/root-1.key > root-1.key
       docker compose run --rm --entrypoint rm signet-setup /var/lib/signet-root/root-1.key

   Lose it and no key can ever be changed or revoked. Whoever has it can make every checker believe a key of theirs.
   **Before you delete it here,** register the first system that cases come from: steps 1 and 2 of
   [Who may say what a case is](#who-may-say-what-a-case-is). It saves bringing the root key back.
3. `docker compose run --rm ledger-bootstrap`, then `docker compose up -d`. The worker writes the ledger's first rows, says in
   its log that nobody has required signed cases yet, and waits.
4. A person requires them: step 4 under [Who may say what a case is](#who-may-say-what-a-case-is). The worker then starts by
   itself, within a minute or so.

SIGNET runs as account 1001, in a container with no network. The worker (account 1000) reaches its socket and its registry
and none of its keys. A command that records what a named person did runs as a third account, `operator` (1002), because
SIGNET refuses such a signature to the worker. Always `run`, which starts a fresh container, and never `exec` into the
worker's own, which a worker that was taken over has had time to prepare:

    docker compose run --rm --no-deps --user operator worker python3 scripts/record_floor_policy.py --floor lens --level enforced --by <name>

Once a day, whether SIGNET is well, and its log held against the ledger. The log first and the ledger
second, into a new folder `compare`:

    docker compose exec -T signet python3 -m signet status --config /var/lib/signet/config.json
    docker compose exec -T signet sh -c 'cd /var/lib/signet && tar -c signatures.log*' | tar -x -C compare
    docker compose run --rm -T --no-deps worker sh -c 'python3 scripts/export_ledger.py --out /tmp/l.json >&2 && cat /tmp/l.json' > compare/ledger.json
    docker compose run --rm -T --entrypoint cat signet-setup /var/lib/signet-public/registry.json > compare/registry.json

Then the two commands under "The comparison is the point", below, for each of the two purposes.

**Back up** the volume `signet_private` (keys and log) as you would a secret, and keep a copy of every registry. Lose the
keys and the root key is needed to name new ones. Lose the newest registry and `signet-setup` refuses to write a first one
over it, because that would forget which keys were revoked. `docker compose down -v` deletes it.

#### Changing or cancelling a key

One command, run by a person. Put the root key back for it, and take it away again after:

    docker compose run --rm -T --entrypoint sh signet-setup -c 'umask 077; cat > /var/lib/signet-root/root-1.key' < root-1.key
    docker compose run --rm --entrypoint python3 signet-setup scripts/signet_keys.py --name row --to row-2
    docker compose run --rm --entrypoint rm signet-setup /var/lib/signet-root/root-1.key

`--name` is `row`, `person`, `head` or `log` (which signs SIGNET's own log). Put the `ICEBERG_LEDGER_SIGNET_MIN_VERSION` it
prints into `.env` at once, restart `signet`, then `docker compose up -d`, and give every checker the new registry and version.
The next change starts from that version or refuses: from an older registry it could bring a cancelled key back.
What the old key signed keeps counting. If it was cut short, run it again with the same words.

**If a key was stolen, or may have been**, add `--revoke-old` and say what still counts. This cannot be taken back:

- `--held-until <row>:<hash>` names the newest row known to be honest. Rows up to it count, in the chain that leads to that hash
  and in no other. Everything the key signed after it is a violation. **Choose the row from a copy the thief could not reach**
  (the customer's twin, an anchor kept elsewhere, SIGNET's log). Too late, and some forged rows count. Too early, and honest
  ones do not. Honest rows after it have to be recorded again.
- `--nothing-counts` believes none of it.

A checker older than this knows only "revoked", and believes nothing the key signed. Until a checker has the new registry it
believes the thief, so hand that out first.

**If all of SIGNET's keys are lost**, its config (which holds no secret) and the root key are enough. Put the config back at
`/var/lib/signet/config.json`, make the folder `/var/lib/signet/keys`, run the command once for each of the four names, and
only then start SIGNET. SIGNET's old log is gone with the volume unless it was backed up, and with it the comparison for every
row before.

`scripts/check_recovery_drills.sh` carries out all of this, and a lost database, on the compose file. It runs in CI.

#### Who may say what a case is

SIGNET shows which program asked for a signature. It cannot show that anybody submitted the case. For that the system a case
comes from signs it, with a key of its own that no machine here holds:

1. On that system: `python3 scripts/evidence_source.py keygen --help`. The private half never leaves it.
2. With the root key at hand: `evidence_source.py register` (in the compose file, `docker compose run --rm -T --entrypoint python3
   signet-setup scripts/evidence_source.py register --registry /var/lib/signet-public/registry.json --root-dir
   /var/lib/signet-root ...`). It prints the new `ICEBERG_LEDGER_SIGNET_MIN_VERSION`, which goes into `.env` at once. Give it `--current-version` the version every checker has now, so that an
   old copy of the registry cannot bring back a key that was cancelled since. An `observer` saw what it reports and may state a whole case. An
   `actor` (a decision engine, an AI) may only state its own claims, which are never judged as fact.
3. That system adds its signed statement to each submission. `governance/source_statement.py` has the exact form, and `sign`.
4. `scripts/record_floor_policy.py --floor source --level enforced --by <name>`, as a person (in the compose file, with
   `docker compose run --rm --no-deps --user operator worker python3` in front). From that row on a case without a source's
   signature is refused, and one on the ledger is a violation in every checker.

**With `FORTRESS_ENV=production` step 4 is not optional.** Until it is done the worker does not start and the ledger records no
decision, and it cannot be undone there. So nothing goes live before the system its cases come from can sign them. Anywhere else
it is a choice, and without it an unsigned case is recorded as before: a worker that was taken over can invent one. **What it shows is that
this source said exactly this. It does not show that it is true**, nor that what Sentinel then found was recorded honestly.

### The signer on its own machine

`deploy/separate-signer/` splits the two. It is worth doing only if **two different people** administer the two machines: two
containers, two accounts or two machines under one person separate programs, not authority.

Needs Docker Compose 2.24 or later. On the signer machine:

1. `docker compose -f deploy/separate-signer/signer.yml run --rm signet-setup --ledger <name>`, and the root key away as above.
2. `docker compose -f deploy/separate-signer/signer.yml up -d`, then `... exec gate cat /etc/signet-gate/host_ed25519.pub`.
3. By hand, not through the writer machine: give the writer's administrator that key, the two printed settings and the registry.

On the writer machine, with `-f docker-compose.yml -f deploy/separate-signer/writer.yml` in every command:

4. Put the two settings, `SIGNER_HOST` and `SIGNER_HOST_KEY` in `.env`, and the registry in the volume `signet_public`.
5. `run --rm -T --no-deps --entrypoint bash signet /opt/separate-signer/link.sh keygen` prints this machine's public key. The
   signer's administrator writes it to `/etc/signet-gate/accounts/ledger-worker` in the gate's volume (owner root, not writable
   by others).
6. `run --rm ledger-bootstrap`, then `up -d`. The worker waits until a person, from their own machine (below), has required
   signed cases.

**People sign from a machine of their own**, never the writer's: the same link with `SIGNER_ACCOUNT=ledger-people`, its key in
`accounts/ledger-people`. Open the port to those machines only. Removing a file from `accounts` and restarting the gate shuts
that machine out at once.

| | Writer machine's administrator | Signer machine's administrator |
|---|---|---|
| Read a signing key | No | **Yes** |
| Have any ordinary row signed, true or not | **Yes** | **Yes** |
| Sign as a person | No, if people sign from elsewhere | **Yes** |
| Change or remove signed rows unseen | No: SIGNET's log shows it, if somebody compares | Not without the ledger's database |
| Stop everything | **Yes** | **Yes** |
| Make a case a source did not sign pass | No, with the source floor enforced | With the ledger's database, **yes**: by signing a row that lifts the floor. That row stays on the chain, and an honest production worker stops on it |
| Decide which keys are believed | No | No: that is the root key, which is on neither |

Both together can rewrite everything, except that they cannot make a source's signature, and cannot reach what somebody else
already holds a copy of.
`scripts/check_separate_signer.sh` attacks this as root on the writer's side. It runs in CI, both sides on one host.

**An older `ledger_anchor` volume** is closed to the `operator` account. Open it once, with the worker stopped:
`docker compose run --rm --no-deps worker chmod 0770 /var/lib/sentinel/anchor`.

### Anywhere else, and moving a ledger that used a shared key

**Before you switch.** It is one way. After the first row SIGNET signs, a row signed with the shared key is
`UNATTESTED`, even with a correct signature.

1. Upgrade everybody who checks the ledger first. An older checker reports an `abv4` signature as invalid. The Rust
   verifier in STACK-Kernel does not know the form either.
2. Run `scripts/bootstrap_ledger.py` once, with the owner login. It widens the signature column; no stored value
   changes. Without it the writer refuses to start and says so.
3. Run SIGNET under its own account on the same machine. In production the writer refuses to start where SIGNET's
   account is its own. `scripts/setup_signet.py` makes its keys, its config and its first
   registry (step 4), with an account number for the worker and one for people. By hand, give it three purposes in its
   config, each with a key of its own. Each label ends with this ledger's name, the same in all:

   | Purpose | Label | Allowed account |
   |---|---|---|
   | `sentinel-ledger-row` | `sentinel-ledger-row/1 <ledger name>` and a newline | the worker's |
   | `sentinel-ledger-person` | `sentinel-ledger-person/1 <ledger name>` and a newline | the ingress's and the operators', **never the worker's** |
   | `sentinel-ledger-head` | `sentinel-ledger-head/1 <ledger name>` and a newline | all of these |

   The second is for what a named person did: a human review, a correction, a reviewer struck off, a floor moved, leave
   for data to go out, a broken chain accepted, a lens taken out. A row of those kinds holds only under its key, and no other row does, so
   **the worker and the ingress must run under different accounts**, or the split stops nobody. Production refuses to
   start without it. List it before the first such row: one signed as an ordinary row before that no longer holds, so a
   reviewer struck off would count again. The worker refuses to start on such a ledger and names those rows; have the
   people record again what should still hold, and it starts.
   Start the worker first. The first start writes rows that say from where on signatures are required, and only the
   worker's account may sign those.
4. Write SIGNET's registry (`signet registry`) and give the file, and separately the root public key, to the writer and
   to every checker.
5. Stop every writer. Unset `ICEBERG_LEDGER_ATTESTATION_KEY`. Put the old key in
   `ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS`, so that rows it signed, and the head anchor it sealed last, still check.
   It can no longer sign anything that counts. Set the four `ICEBERG_LEDGER_SIGNET_*` variables and start.
6. Set SIGNET's `max_connections_per_account` (16 is enough for a worker, an ingress and a command). Without it, any
   account on the machine can hold all of SIGNET's 64 connections, and nothing is written meanwhile.

**Changing SIGNET's key.** `scripts/signet_keys.py`, as above, with `--home`, `--registry`, `--root-dir` and, where
`ICEBERG_LEDGER_SIGNET_MIN_VERSION` is not set, `--current-version`. From the new key's
first row, a row signed with the old key counts nowhere and every check names it. Until that first row exists, a row signed with
the old key still counts, so write one at once. **Never make an old key current again**: the writer refuses, before it asks
SIGNET, and says to make a new one. Its rows could not be told from those of whoever copied it.

**The comparison is the point; schedule it.** Nothing in this repository runs it. Copy SIGNET's log first, export the
ledger second, then, as the person who looks after SIGNET and not the one who looks after the writer:

    python3 tools/signed_digests.py --export ledger.json --signet-registry registry.json --signet-root-key <hex> > list.txt
    signet match-log --log signatures.log --purpose sentinel-ledger-row --list list.txt

Do both again with `--purpose sentinel-ledger-person`: each list holds the rows of one purpose, and a comparison of one
says nothing about the other.

`signed_digests.py` names on its error output each row whose signature or hash does not hold, leaves it out of the list
and exits 1. Use the list all the same: one such row must not stop the comparison, and anybody with the restricted login
can add one. The exit code says that `verify_ledger.py` will have something to report.

`NOT IN LEDGER` means a signature whose row is gone or changed. A writer that stopped between signing and saving leaves
the same trace, so look, and then name that entry with `--explained`.

**When SIGNET is down** nothing is written and nothing else signs. The worker gives back the job it held (one of its few
attempts is used), takes no more, and looks again every 5 seconds. A SIGNET that is frozen or has no free connection
counts as down too: it is back when it answers a request. Each look that succeeds is one refused line in SIGNET's log
(purpose `are-you-there`). One signature may take 5 seconds in all. When SIGNET answers and refuses, the worker stops, since waiting would not help.

**Cost.** Two signatures for each row, one for the row and one for the anchor, inside the append lock. Measured
2026-12-31 on one machine, 150 decisions each way: median 10.1 ms for a decision, against 6.7 ms with the shared key.

**What it does not do.** It does not judge rows: a writer that was taken over can still have a false one signed, and it
will be in both the ledger and the log. It does not know where the chain ends, so it signs any head it is asked to; the
comparison covers rows, not anchors. So a writer and the database owner together can cut unsigned rows off the end and
seal the shorter chain, and every check passes: keep a copy of each sealed anchor somewhere neither can reach. Whoever administers the machine controls both programs. Rows with no
`authorized_by` are signed by nobody, as before.

## Known gaps (see section 4 of the root README for current test numbers)

- Live Claude API round-trip (governed decision path with a real key) is not
  yet verified end-to-end outside of unit-level mocking.
- The two Kubernetes manifest sets above have not been deploy-tested from
  this repo.
