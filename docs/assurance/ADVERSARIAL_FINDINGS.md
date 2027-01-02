# Adversarial findings, January 1, 2027

Five independent attack passes ran on `52310f7`, each with its own scripts and its own copy of the code: SIGNET, evidence,
the applicant's pipeline, privileges, and the sibling repositories. Two more, on the corrected code, are in
`INDEPENDENT_VALIDATION.md`. Attackers **R**, **O**, **K**, **W**, **Q**, **F** are defined in `THREAT_MODEL.md`. Every
finding was EXECUTED unless it says otherwise.

State: **Fixed** (and the attack run again), **Reduced**, **Documented** (a limit, now said plainly), **Owner** (needs a
decision). Section 7 is the evidence-trust campaign of January 1 and 2. What the later passes found in the corrections themselves, and in code all of these passes had read, is in
`INDEPENDENT_VALIDATION.md` as A1 to A4, B1 to B15 and C1 to C6.

## 1. What was broken

| # | Severity | Who | What happened | State |
|---|---|---|---|---|
| EV-1 | High | R | One unsigned decision row closed a real lending obligation for good. `verify_chain` reported the row; the job that acts on rows never asked | Fixed |
| EV-2 | High | R | The same row made a real job disappear as "already done", was served as `integrity_verified`, accepted a reviewer's approval, and became precedent | Fixed. The job is set aside with a reason |
| EV-7 | Medium | R | False floor, revocation, checkpoint, override and lens rows were acted on. A false "report" row switched an enforced floor off | Fixed |
| EV-8 | Medium | R | One malformed precedent row stopped every later decision of that lender. A well-formed one had its false head sealed into real decisions | Fixed |
| EV-3 | Medium | none needed | A contract report read the oldest 5,000 rows and did not say so. A missed deletion after that was not reported | Fixed |
| EV-4 | High | R | A transaction held open with an inserted row breaks the link of the honest row after it, for good | Fixed since: the database checks the link, under the append lock (`APPLY_link_people_settings.md`). A held lock still stops writing |
| EV-5 | Medium | R | One deeply nested row crashed the customer-side verifier | Fixed |
| EV-6, X8 | Medium | R, O | The verifiers disagreed about a filled column that a kind does not hash: one said clean, one said tampered | Fixed: one function rebuilds the row for all |
| EV-9 | Low | R | A nameless legacy row can hold a future `call_sid` | Documented |
| S1 | High | R | One unreadable or copied row stopped the ledger export or the list for SIGNET's log, which hid a rewrite | Fixed |
| S2 | High | R | The 32-bit row number can be used up in about 20 minutes (INFERRED from a measured rate, not run to the end). Then nothing can be written | Fixed for a new ledger. **Owner** for an existing one |
| S3 | High | Q | Revoking a SIGNET key moved the point from which the old shared key stops counting, so forged rows counted | Fixed |
| S4 | Medium | Q | A replaced SIGNET key could still sign rows that counted | Fixed from the next key's first row on |
| S5 | Medium | F | A frozen or crowded SIGNET accepted connections, the worker took it for healthy, and jobs went to dead letter | Fixed |
| S6 | Medium | Registry file | An older registry put back un-revoked a key | Reduced: refused by a running process. `MIN_VERSION` is required in production since `APPLY_link_people_settings.md` |
| S7 | Medium | W with O | Unsigned rows at the end can be removed and the anchor sealed again: every check passes | **Owner**: keep each sealed anchor elsewhere |
| S8 | Low | W | An anchor over 0 rows was accepted and protected nothing | Fixed |
| S9, X3 | Medium | F | Time limits were per read. One byte a second held the ledger's lock for as long as the sender liked | Fixed: one limit for each call |
| P1 | High | M | One NUL character in the AI's answer lost the decision, and the breaker then blocked other people's | Fixed |
| P2, X1 | High | none needed | A denial letter went out for a decision a person had superseded or overridden | Fixed |
| P3 | High | S | A false ratio passed the figure check when the file held any "1 year" or "$0" | Fixed |
| P4 | High | S | A denial whose request named no outcome skipped every check, and was sealed as "the outcome is what was asked for" | Fixed in both lenses. **Owner** for the governor's own trigger |
| P5 | Medium | letter's author | "Word for word" was a substring test: "2 late payments" was found in "12 late payments" | Fixed |
| P6 | Medium | | The approver was not shown the outcome, the governor's part or the findings | Fixed |
| P7 | Medium | | A lost write let an AI concern become "no concern" on the retry | Reduced: the concern stays as its own row and the approver is shown it |
| P8 | Medium | | The applicant's check says `CLEAN` for a denial built on an invented figure | Documented: the claim was cut back to precedent |
| P9 | Medium | S | Figures in words vanished without a trace | Fixed: listed |
| P10 | Medium | operator | Names such as date of birth and address could be listed for the AI | Fixed |
| P11, P13 | Low | | A shared lens was not safe across threads. Control characters were sealed as they came | Fixed |
| P12, P14 | Low | | An upgrade of UAI-2 does not change the lens's label. The audience text names no lender | Documented |
| Priv-P1 | High | R | A held lock kept every worker from starting, without a limit or a message | Fixed: the start gives up and says why. Holding the lock still stops writing |
| Priv-P3 | Low | R | Each login can fill the disk with large objects | Documented |
| X2 | Medium | none needed | An honest correction holding `1e16` or `-0.0` failed verification for good | Fixed: refused, or stored as the database will hold it |
| X4 | Medium | none needed | The human-review routes always looked for the ledger on their own machine | Fixed |
| X5, X6 | Low | M, a dependency | A malformed reviewer answer, a wrong digest or a truthy "no" was taken at its word | Fixed for the reviewer, CNS and DIT. Documented for the conservation kernel |
| X7 | Low | | The guard for what the kernel could not check had no test | Fixed |
| X9 | Low | operator | A misspelt strictness setting silently meant the weakest | Reduced: a warning. **Owner** whether to refuse |
| X10 | Medium | | Documents a reader would be misled by: see section 5 | Fixed |

## 2. Every kind of row

R and K both write straight into the table, as the login the honest writer uses. O can do anything the database can.
PostgreSQL refuses UPDATE, DELETE, TRUNCATE and a chosen number or time from R, for every kind. "Flagged" means all three
verifiers name the row. K's rows verify cleanly everywhere, for every kind: that is what holding the key means.

| Kind | Written by | Signature from now on | R: before this review | R: now |
|---|---|---|---|---|
| `governance_decision` | `append_decision` | Content | Flagged, and acted on (EV-1, EV-2) | Flagged and not acted on |
| `contract_ingest`, `contract_egress`, `contract_approval`, `contract_deletion` | `record_contract_*` | Content | Flagged, not counted. A made-up key could add an arrival or a departure, never remove a duty | Same |
| `regulatory_disclosure` | `record_regulatory_disclosure` | Content | Flagged, not counted | Same |
| `cassette_binding` | `bind_cassette_version` | Content | Flagged. A copied name-only signature or a made-up key could claim an unused label | Flagged. The copy no longer claims it. A made-up key still blocks a label |
| `decision_supersession` | `supersede_decision` | Content (was name only) | Flagged | Flagged |
| `human_selection` | `record_human_selection` | Content (was name only) | Flagged, and listed as real | Flagged, left out |
| `reviewer_revocation`, `floor_policy` | `record_*` | Content (was name only) | Flagged, and acted on | Flagged. A floor is not; a revocation by a made-up key still revokes, on purpose |
| `regulatory_cassette_inserted`, `_removed` | `record_regulatory_cassette_event` | Content (was name only) | Flagged, and listed | Flagged, left out |
| `bar_notice`, `bar_commitment`, `bar_roster` | `record_bar_entry` | Content (was name only), and the signer's own | Flagged, and sealed into decisions or stopping them | Flagged, left out |
| `custodian_checkpoint` | `record_custodian_checkpoint` | Content (was name only) | Flagged, kept the real one out | Flagged, left out |
| `decision_`, `binding_`, `evidence_attestation`, `anchor_reseal` | the ledger, or a person | Content (was name only) | Flagged, no effect | Same |
| `observed_event` | with its decision | None | Accepted, reported as `unlisted` | Same |
| `outcome_harm_event`, `recommendation_shadow_run`, `_score` | `record_*` | Content if it names somebody, else none | **Accepted, clean** | **Same** |
| `attestation_policy`, older `append()` rows, refused-duplicate notes | the ledger | None | **Accepted, clean.** Nothing acts on one, except that a false policy row makes checks stricter | **Same** |

Rows already written keep the signature they have. O can still rewrite a name-only row where neither a later signature nor
an anchor covers it.

## 3. Limits that stay, and were reproduced

- A writer that was taken over records any false row it likes, and every check passes, with SIGNET too. Since then it cannot sign
  as a person, and with the source floor on it cannot invent or change a case (section 7).
- Ledger, anchor and SIGNET's log rolled back together pass everything. Only a copy held elsewhere shows it.
- R can stop writing (the lock, a broken link), and its bad rows stay and are reported for good.
- `timestamp`, `call_sid`, and every column and key that a kind does not use are in no hash, though some are shown to readers.
  `ledger_format_v1.md`, section 7, has the list.
- One row signed through SIGNET can be checked alone: that it is as written, and that the key signed it. That it is still in
  force, or still in the ledger, takes the whole export. With the shared key, whoever can check one row can also forge one.
- A fresh process accepts an older SIGNET registry unless `MIN_VERSION` is set, as production requires.
- A replaced key still counts until the new one signs its first row.
- Revoking a key made every honest row it signed fail. Since then it can be revoked from a chosen row on (section 7, T8).
- The unique index lets one false replacement row stop the honest correction of that decision (`replaces_hash` is taken).
- A detector without keys calls a deletion signed with a made-up key clean. The job that closes obligations now needs a key
  or SIGNET's registry, and refuses to close anything without one.
- The conservation kernel's `accepted` is taken as the kernel gives it. The ZTS tower is the caller's.
- Every dependency runs inside the worker. A hostile one has the worker's powers.

## 4. What held

- About 90 SQL attacks by each of the three logins: granting itself rights, other roles, triggers, rules, row security,
  server files, programs, extensions, sequences, choosing numbers and times. All refused by PostgreSQL. The pre-15 default that
  lets anybody create objects is found and removed by the bootstrap.
- A signature used on other content, another position, another kind or another ledger: invalid. An exact copy of a row: refused.
- Nine malformed signature shapes, non-ASCII included: no crash, not counted.
- Another account asking SIGNET to sign, taking the place of its socket, or standing in for it: refused, and nothing is sent.
- The writer reading SIGNET's key or editing its log: refused.
- Three writers at once: chain sound, 50 of 50 signatures matched.
- Backup, restore, bootstrap and verify, run for real.
- 16 deliberate faults put into the sibling seams: all noticed by the tests. The 17th (X7) was not, and is now.

## 5. Documents that misled

`AUDIT_PLAYBOOK.md`'s hash recipe left out twelve fields, so an auditor following it would have called a sound row altered.
It sent them to a metrics endpoint that does not exist, said no watermark exists, and gave contact addresses that
`SECURITY.md` contradicts. `DEPLOYMENT.md` said the governor's key was not read by this program, and left out the settings that
turn checks off. The old runbook named programs that are gone, and told operators to **drop the ledger table** when a label and
its code disagree. `CONNECTIONS.md` promised a denial the applicant can check. All corrected.

## 6. Sibling repositories

| Repository | Pin against its `main` | If it fails or lies |
|---|---|---|
| CNS `v5.0.0` | Its package is unchanged | Raises: no row. A wrong digest: refused before writing (was: a false alarm for good) |
| SIGNET | `main` adds `match-log`, which the comparison needs. **Recommended bump** | Nothing is written |
| Conservation_Kernel | `main` has security hardening not reached from here (INFERRED). **Recommended bump** | No row, and a truthy `accepted` is believed |
| DIT | Fixes in a path not used here | Recorded as unavailable. Only a real `True` passes |
| Enforcer | Newer, no change that matters here (INSPECTED) | No letter |
| HERALD, UAI-2, ZTS | Same as `main` | A finding, a failed review, no letter |
| GSA-815 | Uses Sentinel at `bc32cf4`, before SIGNET and this review | 427 passed, 3 skipped against both trees |

Sentinel's suite against today's `main` of SIGNET, CNS, DIT, Conservation_Kernel and Enforcer: 2,769 passed, 22 skipped, 6
failed. All 6 check that the installed commit is the pinned one. No sibling was changed.

## 7. The evidence-trust campaign, January 1 and 2, 2027

Who and what is in `THREAT_MODEL.md`; the steps are those of `APPLY_evidence_trust.md`. All EXECUTED unless it says otherwise.
T: found before or while building. H: found by reviewers in what was built.

| # | Severity | Who | What happened | State |
|---|---|---|---|---|
| T1 | Critical | W | A case nobody submitted was recorded as "verified", signed, and passed every check | Fixed **where the source floor is on** (step 2). Without it, as before |
| T2 | Critical | W | A submission of 250,000 was recorded as 90,000, and every check passed | The same |
| T3 | High | S, M | "Verified" meant that the submitter had typed it. An AI could call its own claim an observation | Fixed where the floor is on: a source is listed as observer or actor, and an actor's word is never a fact |
| T4 | High | R | An event row added with the login alone passed every check but one report | Fixed (step 1) |
| T5 | Medium | O | A decision sealed the ids of its events and not what they say | Fixed (step 1) |
| T6 | High | S | Whoever can write to the queue can submit | Reduced: with the floor on, a forged submission is refused. The queue still has no password inside the compose network |
| T7 | Medium | | The auditor's tool never looked at the floors | Fixed (step 3) |
| T8 | Medium | Q | Cancelling a stolen key voided every honest row it signed | Fixed (step 4) |
| T9 | High | H | The signer shared a machine with the writer | Made possible to separate (step 5). Whether two people run the two sides is the operator's doing |
| T10 | High | | A reviewer is the name of an API key or of an account, or is typed | **Stays.** Nothing here shows that a person was there |
| T11 | Medium | | No command and no drill for changing or cancelling a key | Fixed (steps 4 and 6) |
| T12 | High | W, K | The customer's own detector checked no signatures | Fixed (step 3) |
| T13 | High | S | Every API key could both submit a case and record a person's review of it | Fixed (step 7): `ICEBERG_REVIEWERS` names who may review, and a reviewer may not submit |
| T14 | Medium | | With all of SIGNET's keys lost there was no way on, and its log key could not be replaced | Fixed (step 6) |
| T15 | Medium | W | The walks of the chain accepted a correction of a decision that does not exist | Fixed (step 8b) |
| H1 | Critical | W | A second source's report left out or swapped, or a correction replayed on another event: all five checkers passed it | Fixed: the whole-case statement lists every event |
| H2 | High | W | A letter was approved for a case no source had signed | Fixed |
| H3 | High | Q with O | The row judge counted a decision rewritten before the cut | Fixed |
| H4 | High | none needed | The key command could cancel another key than the one named, and say "done" | Fixed |
| H5 | High | none needed | A cancelled key came back by a second change at the same moment, or from an old copy with the same version number | Fixed |
| H6 | Medium | W | A source's corrections could be recorded in the wrong order, so an old figure won | Fixed |
| H7 | Medium | R | The row judge did not ask where an event row stands | Fixed |
| H8 | Medium | W | A signed mortgage case could be filed under another domain | Fixed |
| H9 | Low | R | Extra text in an event that no hash covers. An event id that is a list stopped the audit | Fixed |
| H10 | High | Q | A key replaced before it ever signed was taken for the newer one. With it, a person's floor could be lifted, and three of four checkers agreed | Fixed (step 10) |
| H11 | Medium | O with Q | A process that had judged a row kept its answer after the owner wrote the row anew | Fixed (step 11) |
| H12 | Medium | none needed | The key command, started from an older registry, brought a cancelled source key back | Fixed (step 11) |
| H13 | Medium | W | A decision that leaves its event digests out: the walks reported it, the row judge counted it | Fixed (step 11) |
| H14 | Low | W | A false decision used up a source's number, so a later honest one was reported for good | Fixed (step 11) |
| H15 | Low | none needed | Two key changes at once left SIGNET set to a key that was cancelled | Fixed (step 11) |

H1 to H15 are tests in `Tests/test_evidence_attacks.py`. **What step 11 changed was tested again by its author, and by the checker
of pass C, and not attacked by a separate reviewer.**

**Held:** statements edited, moved to another ledger or episode, or signed by another source; lowering the floor without a person's
signature; a cancelled source key; choosing row numbers; the key command stopped at four points; 27 altered decisions and six odd
event bodies without a crash; an honest retry, a second delivery, and a ledger begun before these rules.

**Cost, measured:** 3,000 false rows about one episode, by the restricted login, take the correction of that episode from 0.03 to
about 2 seconds. With a cut key, each process reads the chain up to the cut once: 20,000 rows in 0.75 seconds.
