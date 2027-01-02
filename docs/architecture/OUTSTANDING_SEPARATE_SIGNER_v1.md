# Outstanding item: a separate signer for row attestation and the head anchor (v1)

Status: **PARTLY COVERED BY SIGNET, required in production (section 14). The head-tracking signer described here is not built.** The next sentence is from before that. Step 1 of section 12 (take the owner password out of the writer) is done; the rest waits for the five decisions in section 11. First written 2026-11-19. Revised 2027-01-01 against `main` @ `d47911b` plus the step 1 branch. Evidence labels: EXECUTED (run), INSPECTED (read in the code or config), PROPOSED (not built). Everything from section 3 on is PROPOSED unless it says otherwise. The body is written for the recommended answers, **A(2), B either, C(1), D(1), E(2)**, because a protocol has to be written for something. Another answer changes the parts marked with that letter. An independent review attacked the first draft of this revision and found ten faults. They are corrected here.

## 1. The problem in plain words

The process that writes the ledger also holds the key that signs it and the file that records where its end was. Whoever takes that process over can add false rows and sign them. If they also get the database owner's login, by any route, they can rewrite history, re-sign the end, and every check on the primary passes.

What the writer service holds now (INSPECTED, `sentinel_os/docker-compose.yml`, `worker`):

- The restricted runtime account's password. It can read and add rows, nothing else.
- The attestation key and the previous keys.
- The head anchor file, on a volume mounted on this service only.

It no longer holds the database owner's login.

What follows (EXECUTED, recorded in the root README and in `docs/delivery-records/APPLY_writer_without_owner_login.md`):

| Attacker holds | Can rewrite old rows | `verify_chain` on the primary |
|---|---|---|
| The writer only | No, the database refuses | Nothing to find in old rows. False new rows that are signed pass |
| The database owner only | Yes | `TRUNCATED`: the anchor disagrees |
| Both | Yes | **OK**, after the anchor is re-sealed |

The third line is what the signer is for. Until then the customer-held twin is the only thing that sees it, and only for rows that reached it first.

### What the first version of this document got wrong or left out

1. It said the ledger "requires the owner password on every construction". True then, but incomplete: the owner connection also compared the head anchor and appended the attestation marker, and the operator commands, the exporter, the twin shipper and the human-review routes used the owner login too. Changing the constructor alone would have left six other ways in.
2. It treated the owner login as table ownership. In the shipped compose file it is a **superuser**: it can also read server files and run programs on the database host.
3. It missed two routes from the restricted account up to the owner: creating objects in the `public` schema (the default before PostgreSQL 15, and kept by a database upgraded from it), and a runtime account that is given a password before it is checked. Both are closed in step 1.
4. Its payload (section 3.4) is out of date. Decisions, cassette bindings, and contract and disclosure rows are signed as `abv3`, which covers the row's hashed content. Two columns are in no hash on any row: `timestamp` and `call_sid`. Every other signed kind is still `abv2`, which covers only the name, the previous hash and the kind (INSPECTED, `governance/ledger_postgres.py`: only their writers pass `content_prehash`).
5. It said a key pair costs a move away from the standard library. The repository already depends on `cryptography` and signs with Ed25519 in `twin_custody.py`, `twin_custodian.py` and `bar_signer.py` (INSPECTED). That cost is already paid.
6. It had no answer for rows that carry no signature, or for a decision written together with its event rows in one transaction. Section 4 does.

## 2. What this item is

A small separate service, the signer, holds the signing key and the anchor. The writer asks it to sign each row and never sees the key. The signer also reads the ledger itself, with a read-only login of its own, and seals the head only when every row since its last seal is one it was asked about.

## 3. Parties and what each may do

| Party | Database | Signing key | Anchor | Signer's own state |
|---|---|---|---|---|
| Writer | read, add | none | read a published copy | none |
| Signer | read six columns (section 4.3) | uses it | writes | writes |
| Bootstrap, run by a person | owner, then exits | none | none | none |
| Auditor, twin, custodian | their own copies | public key only (decision A) | read | read the published log |
| Signer operator | none | may rotate it | none by hand | may approve a recovery, with a second person |

No party has both the database owner's login and the signing key. That is the property to defend in every later change.

## 4. The request contract

### 4.1 What the writer sends

One request for each ledger transaction, sent while it holds the append lock and before it inserts. A transaction can add several rows (a decision and its `observed_event` rows), so a request is an ordered list.

```json
{"v": 1, "ledger_id": "…", "request_id": "uuid",
 "after_entries": 1041, "previous_hash": "<64 hex>",
 "rows": [
   {"record_kind": "governance_decision", "authorized_by": "sentinel_worker:mortgage",
    "content_prehash": "<64 hex>"},
   {"record_kind": "observed_event", "count": 3}]}
```

`content_prehash` is what `abv3` already covers: the hash of the row before its signature is added. The signer never receives applicant data. This is a choice. A signer that received whole rows could recompute them, but it would become a second store of personal data, and it still could not tell whether a decision is true. A writer that sends a wrong prehash gets a signature that fails verification. The signer cannot see that: it would still seal the row. So the seal says *this is the chain the signer saw*, and a separate full verifier, run outside the writer, says *its rows are sound*. Both are needed, and the verifier's failure must raise an alert.

### 4.2 What the signer checks, in order

| Check | Refusal code |
|---|---|
| The caller is known, and may act on this `ledger_id` | `CALLER` |
| Size, shape and rate are within limits | `LIMIT` |
| The caller may sign this `record_kind`, under this `authorized_by` | `POLICY` |
| `after_entries` and `previous_hash` are the signer's own head, after it has caught up (4.3) | `NOT_HEAD` |
| No other request holds this position, or the one that does was never written | `BUSY` |
| The signer is not stopped by an unresolved alarm | `HALTED` |

**The policy line is the one that stops a blind signer.** It covers unsigned rows too, because a worker could otherwise declare a nameless deletion record and have it sealed. Anything not listed is refused.

| Caller | May have signed | May declare without a signature |
|---|---|---|
| Worker, under its own service name only | `governance_decision`, `cassette_binding`, `regulatory_cassette_inserted` and `_removed`, `regulatory_disclosure`, the attestation markers | `observed_event`, in the same request as its decision; the note of a refused duplicate; `attestation_policy` |
| Review service | `human_selection`, `decision_supersession` | nothing |
| Each operator command | only its own kind: `floor_policy`, `reviewer_revocation`, `custodian_checkpoint`, `anchor_reseal`, a bar entry | nothing |
| Contract and retention job | `contract_ingest`, `contract_egress`, `contract_approval`, `contract_deletion` | nothing |

Today one key signs all of them, so a compromised worker can sign an approval in a person's name. Two things to settle while building: the note of a refused duplicate is stored with no kind of its own and looks like a row from the older `append()`, so the request must name it; and a request can hold only one signed row, since the signer cannot know the hash a second one would follow. No current writer needs two.

On success the signer first writes the request to its own log, flushed to disk, then returns the signature and key label for each signed row. The same request sent again gets the same answer. A different request for a position already given out gets `BUSY` until the signer has looked at the table.

A signature therefore means "the service holding this key was asked to sign this content at this position, by a caller allowed to". It does **not** mean a person approved anything, or that the content is true.

### 4.3 Catching up and sealing

The signer has its own database login: `SELECT` on `id`, `record_kind`, `action_type`, `previous_hash`, `current_hash`, `authorized_by_sig`, and no other column. After each request, and on a timer (30 seconds is a starting point), it takes one snapshot, reads the rows after its head and checks that:

1. each links to the one before, starting from **its own** head;
2. each is accounted for by a request: a signed row carries exactly the signature it issued for that position, and an unsigned row is of a kind and number the request declared;
3. at or before its head there are **exactly** as many rows as it sealed, the head still has the hash it recorded, and so does a sample of earlier positions. More rows is an alarm like fewer. The runtime account can no longer choose a row's number (`APPLY_signed_evidence.md`, step 2), but numbers are given out before a row is committed, so one can still land behind the head. A full comparison of all positions runs daily.

Then it adds `(position, current_hash)` for every new row to its own list and publishes a new **seal**: `ledger_id`, epoch, entries, head, time, key label and the hash of the previous seal, signed. A seal is never published for a head that does not extend the last one.

A row nobody asked about stops sealing and raises an alarm. That covers the unsigned record kinds (`observed_event`, notes of a refused duplicate, rows from the older `append`) **without putting a signature on each of them**. It checks that they were declared, by kind and number, not what they say: a compromised writer can declare one thing and write another. Today the anchor treats such rows as ordinary growth and the next honest write seals over them (EXECUTED, `ATTESTATION_COVERAGE_REVIEW_v1.md`).

### 4.4 When something dies half way

| What happens | Result |
|---|---|
| The writer dies before asking | Nothing happened |
| The signer dies before answering | The writer times out and rolls back. The job stays in the queue |
| The writer dies after the answer, before its commit | The position holds an unused signature. The next request finds no row there; the signer logs it `ABANDONED` and gives the position out again |
| The writer dies after its commit | The row is there with the signature issued for it. The timer seals it |
| The signer dies between reading and sealing | It reads again. Its list only grows |

An abandoned signature is a real signature on a row that is not on the chain. So the rule for every verifier is: **a row counts when its signature holds and a seal covers it**, never on the signature alone.

## 5. Who may talk to it

- Mutual TLS with a private certificate authority that signs nothing else. Each caller (the worker, the review service, each operator command) has its own certificate. On one host a Unix socket with the operating system's peer check is a simpler equal.
- The signer's caller table maps an identity to allowed kinds and names. It is a file the signer operator owns, and its hash goes into the log at every start.
- The signer checks the database's TLS certificate, reads `public.ledger_entries` by its full name with names resolved in `pg_catalog` only, and uses an account that owns nothing.
- A stolen writer certificate lets a thief ask as the writer. It is no better than the writer, and revoking it stops it. It does not expose the key.

## 6. Attacks: prevented, detected, or neither

"Prevented" means the act fails. "Detected" means it happens and a check then says so.

| Attack, by a compromised writer unless stated | Outcome | What does it, and what is left |
|---|---|---|
| Use the key outside the signer | **Prevented** | It is not there to use |
| Re-seal the anchor after a rewrite | **Prevented** | No write access, and the signer refuses a head that does not extend its own |
| Sign an approval in a person's name | **Prevented** | Caller policy. The caller that may sign one is now the target |
| Roll back, by offering an older head | **Prevented** | `NOT_HEAD` |
| Replay a request or a signature elsewhere | **Prevented** for a request (`NOT_HEAD`). **Detected** for a signature: it covers the previous hash | |
| Fork: two ledgers from one copy | **Prevented** for the second to ask: one head for each `ledger_id` | A fork that never asks has no seals |
| Two contents for one position | **Detected**: both are in the signer's log and only one is sealed | This is why a signature alone does not count |
| Cut rows off the end (needs the database owner) | **Detected**, within one timer interval | The signer cannot stop a database owner |
| Rewrite a row and re-link the rest (needs the database owner) | **Detected**, within one interval when the head changes, which it does | As above |
| Rewrite a row's content and leave its hash alone (needs the database owner) | **Not by the signer**, which never reads content. **Detected** by a full verifier | Why section 4.1 asks for both |
| Change `timestamp` or `call_sid` (needs the database owner) | **Neither** on the primary | No hash covers them. Only a twin that holds the earlier value shows it |
| Show the signer's login different rows, by a view or row security (needs a database superuser) | **Detected** only by comparing with another copy | The signer should refuse when the table is not a plain table or row security is on. The superuser can hide that too |
| Hold the lock every writer waits for (the runtime login is enough) | **Neither**. Writing stops | No row is added, so only "no seal for an hour" shows it. Limit how long a session may sit idle |
| Add a row without asking, at the end or behind the head | **Detected**: sealing stops | It is also a way to stop the ledger. Section 8 |
| Add a false decision the normal way | **Neither** | Nothing here judges truth. The twin, the customer's own submission check and human review do |
| Write nothing at all about a decision | **Neither** | Only the customer's submission check finds it |
| Hide or hold back the latest seal | **Detected**, if the verifier gets seals from the signer or its off-host copy and refuses an old one | A verifier that reads the writer's copy can be fooled |
| Compromise the signer | **Neither** | It can sign and seal anything from then on. Earlier seals already held by others still bind it |
| Compromise the signer and the database owner | **Neither** on the primary | The twin, and seals already published elsewhere |
| Administer the host both run on | **Neither** | Decision B |

## 7. Keys, and history signed the old way

**Isolation.** The signer's key is readable by the signer's own account only. Not an environment variable: `docker inspect` shows those. A file with mode 0400, or better a key service that signs and never releases the key. The image has no shell. The root file system is read-only. The only inbound port is the signer's.

**A shared secret or a key pair.** With the present HMAC, whoever can check a signature can forge one. Every verifier then has to be guarded like the signer, and the customer can never check alone. With Ed25519 the signer holds the private half and everyone else the public half. A new form, `abv4.<key label>.<signature>`, would cover the same fields as `abv3` and the `ledger_id`, under its own domain tag. Without the `ledger_id` a signature would also hold on a copy of the ledger. It does not fit the present column: a base64 signature needs about 110 characters and `authorized_by_sig` is `VARCHAR(96)`. Widening it is a bootstrap change, changes no stored value, and adds no column.

**Pinning.** The 16-character fingerprint is a label used to find a key. It is never the thing trusted. A verifier holds the full public key, received outside the system being checked.

**Rotation (if A(2)).** A new key starts with a seal signed by the old key that names the full new public key. After a compromise the old key cannot be trusted to introduce the new one, so the new key is published the way the first was, and the last seal known to be good, from outside the signer, marks where trust in the old key ends.

**History (if D(1)).** No row is ever re-signed. `abv1`, `abv2` and `abv3` rows keep verifying with the old HMAC key, which leaves the writer and goes to the signer's operator and the auditor. At the switch a marker row goes on the chain, like `binding_attestation`. After it an `abv2` or `abv3` signature is a **violation even when it verifies**, because the old writer held that key. The first seal covers the head at the switch, so from that moment a full verifier that compares with the seal finds any change to an older row's hashed content, whatever it was signed with. It proves nothing about the time before.

**The writer also checks with this key, and that has to be replaced first.** On every binding it uses the key to pass over a forged cassette binding (INSPECTED, `_standing_binding`). Without a key it counts every binding, and a false one could again claim a version label. It also refuses to start with enforcement or an anchor configured and no key. Public-key verification solves this for new rows. For old ones the signer seals a list of the bindings that stood at the switch, and the writer reads that.

**The shuffle seed.** `derive_shuffle_seed` derives a seed from the signing key. No writer uses it today (INSPECTED). With a key pair a checker cannot re-derive one, so it must be replaced or dropped before the switch.

## 8. When it is down, flooded or stopped

- **Down (if C(1)).** The writer rolls back and writes nothing, so no unsigned row is ever stored. **The queue does not wait long today:** a job gets three attempts, seconds apart, and is then set aside as dead and needs a replay (INSPECTED, `queue_schema.py`, `lua/fail.lua`). Each attempt also judges the case again. So the worker must stop claiming jobs while the signer does not answer. That is part of this work.
- **No local fallback (if C(1)).** The writer has no key to fall back on. After the switch, an old-style signature is a violation.
- **Slow.** The request happens under the append lock, so every append waits for it. Time out after about 2 seconds. The cost for each decision is not measured. Measure it before the switch.
- **Flooded.** Limits for each caller on requests, rows and waiting connections. Health checks on another port. One position given out at a time. Refusals are counted and logged in summary past a limit, or a flood of them would fill the signer's disk and stop it.
- **Stopped by a row nobody asked for.** The runtime account can insert one, and the row cannot be deleted, so a compromised writer can stop the ledger. That is the price of noticing. Only a named person can clear it, with a second person agreeing (if E(2)). That is its own request, the only one accepted while `HALTED`: it names the rows accepted, moves the head over them, and signs the acceptance row that goes on the chain next, as `accept_and_reseal_anchor.py` does now.

## 9. The signer's own record

Every request, granted or refused, is one line in a hash-chained, append-only log: time, caller, `request_id`, position, kinds, name, prehash, answer, and the head after it. Each seal includes the log's latest hash. Each line is copied off the host **before the answer is given**, and each seal as it is made, to somewhere the writer and the signer can add to but not change. The customer's twin is the natural second holder, and the custodian already keeps a log of this shape (`twin_custodian.py`).

Alerts go to a person, not to the writer: a full verification that fails; any `POLICY` or `NOT_HEAD` refusal; a row nobody asked for; the count going down; rows unsealed for more than two intervals; an abandoned position; no seal for an hour; the off-host copy falling behind; a changed caller table.

## 10. Recovery

| What is lost | What to do | Never |
|---|---|---|
| The signer process | Restart. It reads its list and catches up | |
| The signer's state | Restore it from the off-host copy. Because each line left the host before its answer, the copy holds every request. Rows are accepted only if they match it. Rows it does not explain are unproven: compare them with the twin. Two people approve. The next seal says `recovered` | Rebuild the head from the ledger database: that accepts whatever is in it |
| The ledger database, restored from a backup that is behind | The signer refuses: the chain is shorter than its seal. Recover the missing rows from the twin or a later backup. If they are gone, two people start a new epoch that records the last good seal and the gap | Lower the signer's head |
| The signing key, lost | New key, introduced as after a compromise. Rows it signed still verify with the public half, if A(2) | |
| The old shared key, lost after the switch | Rows signed with it can no longer be checked by signature. The first seal and the hashes still hold them. Keep two copies, apart | Re-sign them |
| The signing key, stolen | Stop the signer. Find the last seal held outside it. Everything after it is unproven until compared with the twin | Rotate and carry on |
| The first start on an existing ledger | Full `verify_chain`, compared with the twin's head, two people, then the first seal | Trust the head it happens to find |

A backup that restores the signer and the ledger together, to the same earlier moment, looks consistent. Only a copy held elsewhere shows it. Practise this case first.

## 11. Decisions for the owner

Nothing below is chosen. Each has a recommendation, and the sections above are written for it so that there is something exact to review. A different answer means rewriting the parts marked with its letter.

**A. What kind of signature?**
- (1) Keep the shared HMAC key. No format change. Every verifier can forge, and customers cannot check alone.
- (2) Ed25519 key pair. New `abv4` form and a wider column. Verifiers hold nothing secret. The dependency is already here.
- *Recommended: (2).* With (1), the signer is undone by any one verifier.

**B. Where does it run?**
- (1) A container beside the writer. Cheapest. Stops a compromised writer. Does not stop whoever controls the host.
- (2) Another host, run by other people. Stops the host's administrator too. Needs its own patching, on-call and network path.
- (3) A managed key service holding the key, with either of the above for the head tracking. The key cannot be copied out. The key service alone does not track the chain, so it is not a signer by itself.
- *Recommended: build for (2), prove it as (1), and do not claim independence until it has moved.*

**C. What happens to writes when it is down?**
- (1) Stop. An outage delays decisions. The worker must learn to pause first (section 8), or jobs are set aside as dead within seconds.
- (2) Write unsigned and sign later. No delay. For as long as it lasts anyone can add rows, and an attacker can cause it on purpose.
- *Recommended: (1).*

**D. What happens to rows signed before the switch?**
- (1) Leave them, mark the switch on the chain, and seal the head at that point. The old key stays with the auditor.
- (2) Also publish a file of new signatures over the old rows. Proves no more than the seal, and can be mistaken for signatures made at the time.
- (3) Start a new ledger. Cleanest to check, and breaks the link every later decision has to earlier ones.
- *Recommended: (1).* Re-signing rows in place is not offered.

**E. Who runs it and turns its keys?**
- (1) The team that runs the writer. Simple. One insider still holds both sides.
- (2) A separate person or team, with two people needed for a key change, a recovery or a new epoch.
- (3) The customer or an outside custodian. Strongest. Puts your uptime in their hands.
- *Recommended: (2), with (3) holding the off-host copy.*

B and E go together: another host run by the same person changes little.

## 12. Order of work

1. **Done: the owner password is out of the writer.** `scripts/bootstrap_ledger.py`.
2. Decisions A to E.
3. The refusal cases of section 4.2, the crash cases of 4.4 and the recovery cases of 10, written as tests first.
4. The signer, with its head list, log and seals. At first it **only watches**: it reads the ledger and seals, and the writer does not call it. The third line of the table in section 1 then fails **for anyone who checks against the signer's seal**. `verify_chain` on the primary still reads the writer's own anchor and still says OK, so the verifier, the twin and the auditor must be changed to read the seal. A watcher gets no requests, so it accepts every new row that links: it catches rewriting, not false additions.
5. The writer's own uses of the key are replaced (section 7), and the worker pauses when the signer is down (section 8).
6. The writer asks for signatures. The HMAC key leaves the writer and the marker row goes on the chain.
7. The attack again: as the database owner **and** the writer together, rewrite a row and try to make every check pass.

Step 4 is worth doing alone. It needs decisions B and E, and A for the seal only. It needs nothing from the write path.

## 13. Not covered here

- Authenticating the people named in `authorized_by`. A service signature is not a person's authorization, before or after this.
- The twin's own key handling and the customer's side of custody.
- Anything in the other repositories of the library. CNS in particular has no part in this.

## 14. What SIGNET covers, and what is still outstanding

Added 2026-12-31. This document was written without mention of SIGNET, the separate signer this library already had.
`governance/signet_attestation.py` now connects the two (`docs/delivery-records/APPLY_signet_connection.md`).

| This design | With SIGNET |
|---|---|
| The key is out of the writer (7) | Yes |
| Key pair, `abv4`, ledger name under the signature (7) | Yes. The ledger's name is in the label in front of what is signed |
| Who may ask, for which kinds (4.2, 5) | In part. By account and purpose. What a person did has a purpose of its own, which the worker's account is not given (`APPLY_link_people_settings.md`). SIGNET does not read the row, so it does not refuse by kind: a row signed for the wrong purpose is refused by every checker |
| Signs only what extends its own head (`NOT_HEAD`) (4.2) | **No.** SIGNET does not read the ledger |
| A rewrite is detected (4.3) | Yes, by comparing SIGNET's log with the ledger (`tools/signed_digests.py`, `signet match-log`), when somebody runs it. Not within a timer interval |
| Rows nobody signs are accounted for (4.3) | **No** |
| A signer log in other hands (9) | Yes, on the same machine. Off-host copies are SIGNET's checkpoints, not set up here |
| The worker pauses when the signer is down (8) | Yes, also when it is frozen or answers "busy" |
| An old-style signature after the switch is a violation (7) | Yes, from the first row a listed SIGNET key signed, a key revoked since included. The same holds for a SIGNET key that another has replaced (`APPLY_trust_review.md`) |
| Recovery with two people, epochs (10) | **No** |

**The decisions in section 11.** The owner asked for the connection to be built and did not answer them one by one. It
follows the recommended answers where SIGNET allows: A(2), B(1) as the proving step, C(1), D(1). It is opt-in, so
nothing is decided for a ledger until somebody turns it on. E (who runs it) is a matter of who holds which account, and
is open.

**January 1, 2027: answered.** The owner has since decided them, and five more: see section 4 of
`docs/assurance/PRODUCTION_READINESS.md`. SIGNET is required in production since `APPLY_signet_required.md`. It is still to get a
machine of its own before real customers.
