# Divergence Attestation Protocol (DAP) v1 — Specification

**Status:** reference specification, v1
**Date:** July 18, 2026
**Scope:** the customer-controlled disaster-recovery witness replica ("the twin") for the Sentinel OS V12 governance ledger
**Reference implementation:** `twin_custody.py`, `twin_receiver.py`, `twin_shipper.py`, `twin_sync_worker.py`, `twin_detector.py`, `twin_custodian.py`, `twin_migrate.py`, `twin_probe.py` in this repository, with live conformance tests in `test_twin_custody.py` and `test_twin_live.py`.

This document is the normative part. An independent implementation built from this spec alone, run against the same inputs, must reach the same verdicts. The reference implementation is one realization of it; the wire formats, canonicalization rules, verdict definitions, and the two completeness layers below are the contract.

---

## 1. Purpose and threat model

The Sentinel V12 ledger is a hash-chained, tamper-evident record of governance decisions. On its own it answers "has this ledger been altered since it was written?" It does **not**, on its own, answer a question a regulator or a customer's counsel will eventually ask: *"can the operator of the ledger show me that nothing was quietly dropped, and can they prove it with something they do not solely control?"*

DAP addresses that by shipping every committed ledger row, encrypted, to a replica held under **the customer's** credentials and (optionally) a **neutral custodian's** key. The replica is an external witness. Three properties follow:

1. **Confidentiality from the operator.** Replica payloads are sealed to a key the operator (Sentinel) never holds. Sentinel ships ciphertext and cannot read it back — not from the wire, not from the customer's key file, not from the customer's database.
2. **Divergence is detectable and attributable.** A customer or regulator can compare the replica against the primary and classify every difference: altered (diverge), dropped (missing), or present-on-replica-but-gone-from-primary (extra / wipe evidence). Where custody is neutral, every decryption is logged and signed, so *who read what, and who tried,* is a checked statement.
3. **Completeness has an operator-independent check.** Whether the primary ledger dropped a row *before* it was ever chained is invisible to any check that starts from the ledger. DAP adds a second layer — the Independent Completeness Cross-check (§6.4) — anchored in the customer's own submission record, created outside anything Sentinel can edit.

**Two claims, kept apart.** Under custody model D the claim about the record and the claim about reading rest on different ground, and DAP states them separately. *Cannot secretly change the record* is proven by checks: divergence detection (§6), the custody log (§5), the custodian's log held to the checkpoints kept outside it (§7.4) and to the customer's own key declaration (§7.5). *Cannot read* is trusted by design, with detection only: the custodian holds the decryption key and can read every row; DAP records and attributes every decryption requested through the custodian's API (§7.2), and reading done any other way is not detectable. Every probe report carries both claims under `claims` (§9).

**What DAP v1 does not claim.** It does not make decision-time correctness assertions (whether a governance decision was *right*), it does not cover model-identity or content-addressed-cassette provenance (those are separate W-items — see `twin_w_reconciliation_v1.md`), and it does not prevent a wipe — it makes a wipe *evident after the fact* to a party holding a replica.

---

## 2. Canonicalization (DAP-2)

Two distinct canonical forms appear in DAP. They must not be conflated.

### 2.1 Protocol canonical JSON

Everything DAP itself signs or binds (AAD, custody-log payloads, custodian audit records, submission receipts) uses:

```
json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()
```

Compact separators, sorted keys, UTF-8. This is `canonical_json()` in the reference implementation.

### 2.2 Ledger canonical form (recomputation)

To confirm a decrypted replica payload really is the preimage of the primary's `current_hash`, an implementation recomputes that hash. The recomputation must reproduce, **byte for byte**, the canonicalization the Sentinel ledger used at append time. That form uses Python's **default** `json.dumps` separators (not the compact form above):

```
hashlib.sha256(json.dumps(canonical_entry, sort_keys=True, default=str).encode()).hexdigest()
```

There are two shapes of `canonical_entry`, selected by `record_kind`:

- **Base rows** (`ledger_postgres.append`): keys `action_type, node, previous_value, applied_value, reason, data, previous_hash`.
- **Governance decisions** (`ledger_postgres.append_decision`, `record_kind = "governance_decision"`): keys `record_kind, action_type, node, cassette_version, input_data, policy_parameters, reasoning, output, previous_value, applied_value, parameter_changed, previous_hash`, plus `cassette_hash` **only if** a cassette snapshot was captured.

The mapping from stored columns to these keys (e.g. the stored `reason` column supplies `reasoning` for decisions; `decision_output` supplies `output`) is implemented in `recompute_current_hash()`. Conformance requires matching it exactly; the reference test `test_recompute_matches_every_live_ledger_row` pins it against real ledger rows.

> **Note on `call_sid`.** Governance-decision rows carry `call_sid` both as a column and inside `input_data`. Base rows leave the column null and carry any identifier inside `data`. Implementations resolving a row's identifier must read the column first and fall back to the row JSON.

---

## 3. Envelope format (DAP-3)

Each replicated row is sealed into an envelope using standard primitives only — X25519 ECDH, HKDF-SHA256, AES-256-GCM — composed, never hand-rolled.

### 3.1 Sealing

```
ephemeral X25519 keypair  (per seal)
shared   = ECDH(ephemeral_priv, recipient_pub)
key(32)  = HKDF-SHA256(shared, salt=None, info = b"twin-dap-v1|" + sha256(AAD))
ct       = AES-256-GCM(key, nonce(96-bit random), plaintext, associated_data = AAD)
```

The payload cipher is AES-256-GCM. The standing statement "AES-256 at rest; the customer holds the keys; Sentinel holds no key material" is therefore literally true under both custody models.

### 3.2 Envelope object

```json
{
  "v": 1,
  "alg": "X25519+HKDF-SHA256+AES-256-GCM",
  "epk":   "<base64 raw 32-byte ephemeral public key>",
  "nonce": "<base64 12 bytes>",
  "ct":    "<base64 ciphertext incl. 16-byte GCM tag>",
  "recipient_fp": "<sha256(recipient_pub)[:16] hex>"
}
```

### 3.3 AAD slot-binding — the load-bearing property

The Associated Data is the protocol-canonical JSON of exactly:

```json
{"replica_id": "<id>", "primary_id": <int>, "current_hash": "<hex>"}
```

Because the AAD is authenticated by GCM **and** folded into the HKDF `info`, a sealed envelope opens **only** in its own slot. Sentinel cannot move a validly sealed blob to a different `primary_id`, a different replica, or a different hash position without the open failing. This is what makes "cut-and-paste" or "replay an old sealed row into a new slot" attacks fail closed. Verified by `test_slot_binding_prevents_envelope_relocation` and the three wrong-AAD variants in the live suite's deep-verification path.

### 3.4 Opening

An implementation MUST reject (as a hard error, not a silent empty result):

- version/alg mismatch,
- wrong recipient key,
- any AAD field altered (wrong slot),
- any ciphertext or tag tampering (GCM failure).

---

## 4. Receiver API (DAP-4)

The receiver runs under the customer's credentials against a database the operator's roles cannot connect to. All routes are under `/replica/{replica_id}`.

| Method + path | Auth | Behavior |
|---|---|---|
| `POST /register` | pinned customer key + signature¹ | Create replica metadata (custody model, recipient pub + fp, customer signing pub, ship token, read token, SLA `max_lag_seconds`, `retention_days`, `is_primary_evidence`). Idempotent. A replica registered without a read token refuses every read. |
| `GET  /meta` | `Bearer <read_token>` | Metadata minus both tokens. |
| `POST /entries` | `Bearer <ship_token>` | Store one sealed entry. **Append-only + idempotent** — see §4.1. |
| `GET  /head` | `Bearer <read_token>` | `{max_primary_id, count}`. |
| `GET  /entries?after_id=&limit=` | `Bearer <read_token>` | Entries ordered by `primary_id`. |
| `POST /custody-event` | `Bearer <ship_token>` | Append a customer-signed custody event to the hash-chained custody log — see §5. |
| `GET  /custody-log` | `Bearer <read_token>` | The full custody log for regulator verification. |

¹ Registration requires an operator-pinned customer key and a signature from it (`TWIN_CUSTOMER_KEYS_FILE`). The reference implementation binds `127.0.0.1`, and the database credential is the remaining trust boundary. A production deployment still fronts the receiver with the customer's own authentication (§4.6). The ship token guards the write routes, and the ship-token check on `POST /entries` is always enforced because it is what stops an unauthorized party writing history into the replica. The read token is held by the customer, so a detector or regulator can read without the ship token. The obligation and cohort-review routes, which also take the ship token, are not listed in this table.

### 4.1 Append-only and idempotency

`(replica_id, primary_id)` is unique. On `POST /entries`:

- **New** `primary_id` → `201`-equivalent `{"status": "stored"}`.
- **Identical** re-delivery (same `previous_hash`, `current_hash`, `call_sid`, and byte-identical envelope) → `200 {"status": "duplicate"}`. This makes the transport safely at-least-once.
- **Conflicting** re-delivery (same `primary_id`, any different content) → **`409`, refused**. The receiver never mutates a stored entry. History already in the customer's custody is not the shipper's to rewrite.

### 4.2 Structural validation

An envelope missing any of `v, alg, epk, nonce, ct, recipient_fp`, or whose `epk`/`nonce`/`ct` are not valid base64 of the required lengths (`epk` 32 bytes, `nonce` 12 bytes, `ct` ≥ 17 bytes), is refused **`422` at the door**. A torn or partial delivery surfaces immediately rather than resting in storage. Verified by `test_structural_envelope_validation` and the torn-delivery live test.

### 4.3 Order independence

Entries may arrive in any order. The receiver stores by `primary_id`; chain order is reconstructed at verification time from `primary_id` + hash linkage. Wall-clock arrival time is never used for ordering. Verified by `test_out_of_order_delivery_reconstructs_chain` (deliver 3,2,1 → chain intact).

### 4.6 Deployment note

The reference receiver is the customer's process and DB boundary, not a hardened public service. Production customers put their own authN/Z in front of registration and reads, use durable storage, and may co-locate the receiver on operator hardware — the credential and key boundaries, not the rack, are what make the replica the customer's.

---

## 5. Custody log contract (DAP-5-log)

Each replica carries a hash-chained, customer-signed log of custody events (creation, evidence designation, rotation, migration A→D).

The **caller** (customer tooling) signs the protocol-canonical content payload:

```json
{"replica_id": "...", "event": "...", "detail": {...}, "actor": "..."}
```

with its Ed25519 signing key, and supplies `signer_pub`. The **receiver** assigns `seq` (monotonic per replica) and `prev_hash` (previous entry's `curr_hash`, or `"genesis"`), computes `curr_hash = sha256(canonical_json({replica_id, seq, event, detail, actor, prev_hash}))`, and stores the record. Optimistic-concurrency: a caller may pass an expected `seq`/`prev_hash`; a mismatch returns `409` with the expected values.

A regulator verifies the log by (a) walking the chain — each `prev_hash` equals the prior `curr_hash`, each `curr_hash` recomputes — and (b) verifying `signer_pub` over the content payload for every event. Implemented in `twin_probe.verify_custody_log`.

---

## 6. Divergence detection and verdicts (DAP-6)

Detection runs entirely on customer-side inputs: the replica (via receiver API), the **primary hash feed** (a read-only credential exposing `id, call_sid, previous_hash, current_hash, timestamp`, and for a decision with no `call_sid` the `submission_job_id` in its `decision_output` or else the `episode_id` in its `input_data`, which is its job id — hashes and identifiers, never an operator-authored verdict), the customer's **submission record** (§6.4), and optionally decryption authority for deep verification.

### 6.1 The covered window — how a witness is scoped

A replica witnesses a **defined window** of the primary stream. It can only be held accountable for rows *within* that window. The window is a `(lo, hi)` range of `primary_id`:

- If the caller supplies a range, that is the window.
- Otherwise it runs from the replica's oldest synced row to the newest row on either side: the replica's newest or the primary feed's newest, whichever is later.

A row the primary holds that is newer than the replica's newest is inside the window: PENDING while it is younger than the SLA, MISSING after it, so a feed that stopped, or rows held back at the end of it, show without a submission record. The report also names such rows in `beyond_replica: {rows, first, last}` (null when there are none), and the command line prints a warning. (Until 2026-12-30 the window ended at the replica's own newest row and these rows were left out of the comparison.)

Rows before the replica's first synced row are outside the window: not-yet-covered, not "missing". Those, and rows dropped before they were ever chained, are why the completeness layer of §6.4 exists.

The covered window is reported in every detection result as `covered_window: {lo, hi}`.

### 6.2 Per-entry verdicts

Evaluated over the scoped feed:

- **MATCH** — present on both sides; `previous_hash` and `current_hash` agree; and, when deep verification is enabled, the envelope opens and the decrypted payload recomputes to `current_hash`.
- **DIVERGE** — present on both sides but different. Sub-cause:
  - `clear_hash_mismatch` — the replica's clear `previous_hash`/`current_hash` disagree with the primary.
  - `envelope_unopenable` — clear hashes agree but the sealed payload fails to open (tampered ciphertext, wrong/*rotated-away* key).
  - `payload_hash_mismatch` — the envelope opens but the decrypted row does not recompute to the stored hash.
  - `call_sid_not_the_rows`: the slot's clear `call_sid` is not the one in the row it holds (deep verification only).
- **MISSING** — expected within the window but absent from the replica after the SLA. Sub-cause:
  - `present_on_primary_not_replica` — the row exists on the primary (withheld or lagging ship).
  - `absent_everywhere` — from the ICC: the customer submitted it, the primary never shows it (dropped before the ledger — the gravest case).
  - `correction_not_identified`: from the ICC: the submission is a declared correction, and the primary holds a correction of that episode that does not say which submission it records, which is how corrections were written before December 31, 2026 (§6.4).

Plus two non-verdict / anomaly classes:

- **PENDING** — absent but younger than the replica's `max_lag_seconds` SLA. Not a finding. The age comes from the primary's `timestamp`, which no hash covers, so two rules bound it: a row dated further ahead than the SLA is MISSING, and so is a row older than one the replica has held for longer than the SLA by its own `received_at`.
- **EXTRA** — present on the replica but absent from the primary within the window. This is the **wipe / rewrite evidence class**: the customer's copy holds history the primary no longer admits to. Sub-cause `extra_on_replica_absent_on_primary`. Verified by `test_wipe_detection_via_extras`.

### 6.3 Chain-order check

Over the replica's own entries ordered by `primary_id`: each row's `previous_hash` must equal the `current_hash` of the row before it. A break is reported as `replica_linkage_break`, unless the primary feed shows a row in between: that row is then MISSING or PENDING, and the gap is reported once. Ids may skip without a break (a rolled-back insert burns one), so a gap in ids alone is not a finding. (Until 2026-12-30 only rows with adjacent ids were compared, so a row deleted from the primary before it shipped left no trace without deep verification.) Clocks are never consulted here or for a row that is present, so clock skew is not a divergence source — verified by rewriting `received_at` five years into the future and observing the verdict unchanged.

### 6.4 Independent Completeness Cross-check (ICC) — the named clause

**This is DAP's distinctive contribution.** Any check that begins from the ledger cannot detect a row that was dropped *before* it was chained — there is nothing in the chain to be missing. The ICC anchors completeness in a source the operator does not control: the customer's **own submission record**, a log of every `202`-accepted submission (`{"sid" | "job_id", "t"}`) written by the customer's submitter at submission time.

For each submission-record entry whose `sid` is not on the replica:

- if the `sid` **is** on the primary feed → `present_on_primary_not_replica` (a ship/replication gap),
- if the `sid` is **not** on the primary feed → `absent_everywhere` (dropped before the ledger). The whole feed is read for this, not only the window.

**Which id a row answers for.** The `call_sid` in its hashed body. For a governance decision that has none: the `submission_job_id` in its hashed output, which the ledger seals on every correction and on any decision whose job id is not its `episode_id`; or else, on a first decision, the `episode_id`, which is the job id the ingress returned. Events and refused writes that name the same episode do not answer for it. A correction with no `submission_job_id` (written before December 31, 2026) answers for nothing: a submitted correction that matches no row is `correction_not_identified` when the primary holds such a row for that episode, and `absent_everywhere` when it holds none. A submission that was accepted and then refused by the worker, or a correction that changes nothing, has no decision row of its own and is reported; its job status says why. The check is on ids, not content: a changed resubmission accepted under an id already recorded is not told apart from the first.

Age vs SLA decides PENDING vs MISSING as elsewhere, and the age is the submission record's own: a row the feed calls young does not excuse a submission older than the SLA. The replica's `sid` travels in the clear and no hash covers it, so with deep verification a row answers for a submission only through the job id its hash covers; without a key the clear value is all there is, and a relabelled row is not caught. The ICC is what lets a customer state "every call I accepted is accounted for" rather than only "the ledger I was shown is internally consistent." Verified by `test_forced_omission_caught_by_icc`, including the `absent_everywhere` (ghost submission) case.

---

## 7. Custody model D — neutral custodian (DAP-7)

Under model D the recipient key belongs to a neutral custodian process running under its own credentials. Decryption happens only through the custodian's API; every attempt — granted or refused — is logged and signed (past an hourly number, refused ones as a signed count, §7.6).

### 7.1 Endpoints

| Method + path | Behavior |
|---|---|
| `GET  /public-keys` | Recipient public key + fingerprint, and the custodian's log-signing public key. |
| `POST /register-replica` | Register a replica's customer signing pub (authorizes future decrypt and statement requests). Granted only when the custodian's own operator listed that exact key for the replica (an owner-only enrollment file) and the body's `reg_sig` is the key's signature over `{purpose: "custodian_register", replica_id, customer_sign_pub}`. Replacing a registered key also needs `prev_sig`, the current key's signature over `{purpose: "custodian_rotate", replica_id, old_customer_sign_pub, new_customer_sign_pub}`, unless the current key was revoked. A replaced key is retired and never accepted again. Grants and refusals are logged with the full key. |
| `POST /revoke-key` | Revoke a replica's registered key at once, by its own signature (`revoke_sig` over `{purpose: "custodian_revoke", replica_id, customer_sign_pub}`) or with the custodian operator's secret. The key is retired: decryption and statements under it are refused, and it can never be registered again. Logged either way. |
| `POST /decrypt` | Decrypt one envelope **iff** the request carries the customer's valid Ed25519 signature over `{replica_id, primary_id, nonce, requester}`, the replica is registered, and the nonce is unused. The envelope is opened in the slot `{replica_id, primary_id}` the signature names, with only `current_hash` taken from `aad`, so an envelope of another replica or row does not open (`422`). Grants and refusals are both logged with the claimed `requester`. |
| `GET  /audit-log` | The custodian-signed audit log: one hash chain per replica (each record carries `chain`, the replica id it concerns, with its own `seq` and `prev_hash` from `genesis`), and the custodian's own chain (`chain` empty) for requests that name no usable replica id. `?replica_id=ID` returns that replica's whole chain. |
| `GET  /checkpoint?replica_id=ID` | A checkpoint of that replica's chain, signed with the log key: `{purpose: "custodian_checkpoint", chain, seq, head_hash, issued_at}` plus `sig`. `seq` is the chain's record count and `head_hash` the last record's `curr_hash` (`0` and `genesis` for an empty chain). Issuing one writes nothing to the log. |

### 7.2 Authorization and replay

A decrypt requires the customer's signature over the auth payload, from a registered key that is not revoked, and the log records each request's nonce so the customer can match every grant against the requests it really sent (`twin_probe.py --sent-nonces-file`). Nonces are single-use — a replayed authorization is refused and logged. A request with a bad signature is refused `403` **and still logged**, with the requester it claimed to be. This is the attribution layer: "the operator requested zero decrypts in this window" becomes a signed, independently verifiable statement, and "the operator *tried* and was refused" is equally on the record. Verified by `test_custodian_attribution_grants_and_refusals` (valid grant logged as `customer-audit`; forged request claiming `sentinel` refused and logged).

### 7.3 Audit-log verification

`verify_audit_log(events, log_sign_pub)`: walk every chain in `events` (`prev_hash`/`curr_hash`, each from `genesis`) and verify the custodian's signature on every record. The whole log and one replica's chain verify the same way. Records written before chains were split carry no `chain` field and verify as the one chain they were. Importable and used by the probe.

A record holds only what JSON can carry in UTF-8: a claimed value that cannot be written there is logged as text that says what it was, one longer than 1000 characters is cut and marked with the length sent, and a replica id that cannot be written whole goes on the custodian's own chain.

### 7.4 Checkpoints kept outside the custodian

The custodian holds its log key, so a log it shortened or rewrote and signed again verifies under that key. Checkpoints close that gap for everything after the first one: a copy kept by someone else is a record the custodian cannot reach. The customer keeps copies in its own custody log on the twin (§5, event `custodian_checkpoint`, detail the signed checkpoint, signed by the customer's key); Sentinel's side keeps copies on the primary ledger as `custodian_checkpoint` rows (`PostgreSQLLedger.record_custodian_checkpoint`, which refuses a checkpoint the pinned log key did not sign). `scripts/record_custodian_checkpoint.py --into twin|ledger` keeps one copy either way; it is meant to run on a schedule from both sides, and nothing runs it on its own.

`check_checkpoints(chain, chain_events, copies, log_sign_pub, max_age_seconds=None, now=None)` holds one chain, as served now, to every kept copy of that chain:

| Finding | Meaning |
|---|---|
| `custodian log is shorter than the checkpoint at seq N kept by S` | Records the custodian signed for were removed. |
| `custodian log differs from the checkpoint at seq N kept by S` | History the custodian signed for was rewritten. |
| `custodian signed two different heads for seq N` | Two histories, each signed by the custodian: its own proof that it showed different logs to different parties. |
| `checkpoint kept by S is not signed by the custodian log key` | A copy that does not follow the protocol. |
| `no custodian checkpoint recorded in the last T seconds` | Only with `max_age_seconds`: no copy is fresh enough, or there is none. A copy is as fresh as the earlier of when its keeper recorded it and when the custodian signed it (`issued_at`), so neither a keeper recording an old checkpoint again nor a custodian clock running ahead makes a silent custodian look current; a copy whose times are not both finite numbers counts for nothing. A custodian clock running behind makes its own copies look older, which can only cause this finding early. |

Limits: nothing the custodian changed before the first kept checkpoint is caught, and two parties acting together (the custodian and whoever keeps the copies on one side) are outside what one party's copies can show. Checkpoints say nothing about what the custodian can read: under model D it holds the decryption key.

### 7.5 The customer's key declaration

The custodian's operator can revoke a customer's key and register one of its own, and a custodian can register a key that was never the customer's from the start. The custodian's own rules cannot stop an operator who runs other code, so the check is made from outside. The customer keeps a **declaration key**: a signing key it keeps offline and uses for nothing else (not its everyday key, never registered with the custodian), whose public half it records at setup. With it the customer signs, and keeps in its own custody log on the twin (§5, event `customer_key_declaration`), the full history of the signing keys it has authorized for the replica:

```json
{"purpose": "customer_key_declaration", "version": <int, from 1>,
 "authorized": [<every signing key the customer authorized, full public keys, sorted>],
 "retired":    [<the authorized keys it no longer uses, sorted>]}
```

The custody event is signed by the declaration key over `{replica_id, event, detail, actor}`, like every custody event. `scripts/record_key_declaration.py` keeps one; run it at setup, and around each rotation (declare the new key, rotate at the custodian, declare the old one retired). Every key a declaration names is a full public key, so matching never depends on a shortened fingerprint; fingerprints appear in findings as labels only.

`assess_key_declaration(custody_events, replica_id, declaration_pub)` reads the declarations. The twin accepts a custody event from anyone holding the ship token, and the operator's side holds it, so only a declaration signed by the pinned declaration key, for this replica, that reads back exactly as written, counts; any other is listed under `ignored`. The newest version counts. A declaration whose version repeats or goes below one already seen is listed under `stale` and changes nothing, so an older declaration sent again cannot undo a retirement.

With `--declaration-key`, the probe holds every key the custodian registered for the replica (granted `register_replica` records) to the newest declaration, in place of the single-key check against `--sign-key-file`. The **active key** is the last key registered, unless a granted revocation of it came after.

| Finding | Meaning |
|---|---|
| `key(s) the customer never declared registered: FP at seq N` | The custodian registered a key the customer never authorized: the operator's key swap, or a fake first key. |
| `the custodian's active key FP is one the customer retired` | The custodian still treats as current a key the customer stopped using. |
| `two different declarations signed for version N` | The declaration key signed two histories for one version. |
| `no customer key declaration signed by the pinned declaration key` | A declaration key was pinned and nothing it signed is in the twin. |

Limits: the active key is read from the order of the custodian's log, which is protected only from the first kept checkpoint on (§7.4), so a change made before any copy was kept is not caught. A registration logged without its key (written before keys were logged) cannot be checked and is listed, not counted. A customer that loses its declaration key cannot declare a new key until it sets up a new declaration key and the probe is given it; until then a rotation reads as a finding, a false alarm and never a missed swap.

### 7.6 Limits on requests

Anyone who can reach the custodian can send it requests, and its log is kept for good, so both are bounded. Each number is the custodian operator's to set (`DEPLOYMENT.md`).

| Limit | Default | What happens past it |
|---|---|---|
| Size of a request body | 8 MiB; 64 MiB for `/sign-statement`, which carries the whole chain | `413`, before the body is parsed. Recorded as `request_too_large` on the custodian's own chain. Bodies being received at one time are held to four of the largest (`503`). |
| Requests a customer's signature authorized, for each replica | 12,000 a minute | `429` with `Retry-After`. Counted after the signature and the nonce are checked, so no one else can use up a customer's allowance. The nonce is not spent: send the same request again. |
| Records nobody had to be authorized to cause: refused requests, and repeats that changed nothing | 200 an hour for each registered replica and kind of request; all unregistered ids share one number | Answered as before, counted instead of logged. |

The count is a signed record, `{event: "requests_not_logged", request_event, count, from_ts, to_ts}`, on the replica's chain (the custodian's own for unregistered ids): one when the number is reached, one after each hour, when the log is next read or the next such request comes, and one at a clean stop. A count not yet written is lost if the custodian is killed; the first record still says the number was reached. The probe reports the counts and does not call them a finding, since anyone can cause them. Every grant, and every request the customer's signature authorized that then failed, is always logged in full.

Limits: connections, and reads of the log, are not bounded here. Put a proxy in front of a custodian others can reach.

---

## 8. Custody migration (DAP-8)

Migration (e.g. A→D) re-seals the **seal layer only**. It runs under the customer's credentials against the customer's own replica database — the receiver deliberately exposes no envelope-mutation endpoint, so the operator cannot perform it over the wire.

For each stored entry: open with the old key (AAD = the entry's own slot), re-seal the identical plaintext to the new recipient key **using the same AAD slot**. Because the slot is unchanged, deep verification holds across the migration. Any single open failure **aborts** the whole migration (no partial re-encryption). On success, replica metadata is updated and a customer-signed `custody_migration` event (old fp, new fp, entry count) is appended to the custody log. After re-sealing, the old key no longer opens any stored envelope — the customer's final step is to retire it. Verified by `test_custody_migration_A_to_D`: old key fails afterward, custodian opens and deep-verifies, signed event present.

---

## 9. Conformance probe (DAP-9)

The probe is the regulator's one-command red button, run on customer-side inputs with no operator cooperation:

```
twin_probe.py --receiver-url URL --replica-id ID --feed-dsn DSN \
  [--submission-record FILE] [--sla-seconds N] \
  [--read-token TOKEN] [--key-file KEY | --custodian-url URL --sign-key-file KEY] \
  [--custodian-log-key KEY] [--sent-nonces-file FILE] [--checkpoint-max-age SECONDS] \
  [--declaration-key KEY] [--production]
```

It emits a single JSON object and exits `0` iff conformant, `2` otherwise:

```json
{
  "probe": "DAP-9", "dap_version": 1, "conformant": <bool>,
  "profile": "production" | "development",
  "missing_inputs": [...],       // customer-side inputs this run lacked
  "claims": {
    "cannot_secretly_change_the_record": {"basis": "proven by the checks in this report",
        "result": "holds" | "partly shown" | "not shown", "checks_not_run": [...]},
    "cannot_read": {"basis": "trusted by design, detection only",
        "custody_model": "A" | "D" | null, "statement": "..."}
  },
  "detection": { ...§6 result, incl. counts and covered_window... },
  "custody_log": {"ok": <bool>, "events": <int>, "kinds": [...]},
  "custodian": null | {
    "log_verified": {"ok": <bool>, "records": <int>, "chains": <int>},
    "decrypt_grants_by_requester":   {"<who>": <n>},
    "decrypt_refusals_by_requester": {"<who>": <n>},
    "requests_not_logged": {"<kind of request>": <n>},   // §7.6; not a finding
    "checkpoints": {"copies": <int>, "newest_recorded_at": <epoch|null>,  // freshest copy, by the earlier of its two times
                    "log_length": <int>, "stale": <bool|null>, "findings": [...]},
    "key_declaration": null | {"version": <int|null>, "ignored": [...], "stale": [...],
                    "active_key": <fingerprint|null>, "active_key_retired": <bool>,
                    "undeclared_registrations": [{"seq": <int>, "fingerprint": "..."}],
                    "findings": [...]},
    "findings": [...]
  }
}
```

`conformant` is true iff detection is CLEAN, the custody log verifies, and (model D) the custodian audit log verifies with no finding, the checkpoint findings of §7.4 and the declaration findings of §7.5 included, and, in a production run, no customer-side input is missing.

**Production runs.** A run is a production run when `--production` is given or the repo's production switch is set (`FORTRESS_ENV=production`, which the production image sets). Every report names its `profile` and lists in `missing_inputs` the customer-side inputs the run lacked: a custody model (`--key-file` or `--custodian-url`), and under model D the declaration key (`--declaration-key`), the custodian log key recorded at setup (`--custodian-log-key`) and at least one kept checkpoint copy that the check of §7.4 verified (a copy for another chain, which anyone holding the ship token could keep, does not count). In a production run any of them makes the probe non-conformant, so the customer's own checks cannot be skipped by leaving their inputs out; outside production they are listed and the verdict is as it was. The record of sent nonces stays optional in both. A regulator should accept as production evidence only a report whose `profile` is `production`. Under model D the probe reads the checkpoint copies kept in the customer's custody log and on the primary ledger (over `--feed-dsn`) and holds the replica's chain to all of them; with no copies and no `--checkpoint-max-age` that check finds nothing. Every field the probe reports is derived from the documented DAP interfaces, so an independent probe built from this spec must reach the same verdict on the same inputs. Verified by `test_probe_clean_and_seeded_findings` (clean → conformant, exit 0; one tamper + one omission → exact counts, exit 2).

---

## 10. Transport (DAP-5)

Shipping reuses the existing V12 `TransmissionQueue` unchanged:

- The **shipper** tails committed ledger rows (read-only), seals one job per replica target, and enqueues on the `twin_sync` queue with `job_id = "{replica_id}|{primary_id}"` (idempotent). A Redis cursor per replica advances only after enqueue (at-least-once). The shipper does **no** writes to the primary path.
- The **sync worker** claims jobs and delivers over HTTP, mapping transport failures onto the existing `Reason` vocabulary (see `twin_failure_taxonomy_v1.md`): connect-refused → `SERVICE_INTERRUPTION` (retryable); read-timeout/partition → `NETWORK_LATENCY` (retryable); receiver `422`/`409` → `DATA_CORRUPTION` (dead-letter); `401` → `UNCLASSIFIED` (dead-letter); `5xx` → `SERVICE_INTERRUPTION` (retryable).

Because shipper and worker are out-of-band, a dead replica, a full sync queue, or an offline receiver slows nothing on the primary path. Verified by `test_never_blocks_primary` (primary appends stay fast with the twin queue backed up against a dead receiver).

---

## Appendix A — verdict quick reference

| Verdict | Meaning | Sub-causes |
|---|---|---|
| MATCH | identical, deep-verified | — |
| DIVERGE | present both, different | `clear_hash_mismatch`, `envelope_unopenable`, `payload_hash_mismatch` |
| MISSING | expected in-window, absent after SLA | `present_on_primary_not_replica`, `absent_everywhere` (ICC), `correction_not_identified` (ICC) |
| PENDING | absent, within SLA | — |
| EXTRA | on replica, gone from primary | `extra_on_replica_absent_on_primary` (wipe evidence) |

## Appendix B — the two completeness layers

| Layer | Anchored in | Catches | Blind to |
|---|---|---|---|
| Feed comparison (§6.2) | primary hash feed | within-window alteration and drop | rows dropped before the ledger; rows before the replica's first |
| ICC (§6.4) | customer submission record | any submitted `sid` absent from the replica, incl. pre-ledger drops | anything the customer never recorded at submission |

Neither alone is sufficient; together they close the gap.
