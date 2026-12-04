# Delivery record: fixes from the independent check of Binding Precedent

Branch `claude/new-session-k4aims`, from `main` @ `2ee4ab2`. Date: December 4, 2026.
Brought up to date with `main` @ `7ff6d26` (sentinel_os #160 and #161) by a merge
commit on the same day; see "The merge with main" below.

The Binding Precedent work (sentinel_os #157) was checked on `main` by three
verifiers that did not write it (RACE Phase 2). This record covers what was
fixed as a result, and two small pieces of earlier-agreed work that share the
branch. Nothing here wires the lens into a worker.

## Steps

| Step | What changed | Found by |
|---|---|---|
| 1 | The three fault-injection switches left `twin_shipper.py` and `twin_sync_worker.py` for test-only wrappers (`Tests/twin_fault_shipper.py`, `Tests/twin_fault_sync_worker.py`). | Earlier review |
| 2 | `scripts/record_floor_policy.py`: a command to arm, show and release a floor, naming who did. | Earlier review |
| 3 | The replay reads the hashed column (`decision_output`) when a row carries both names for it. | Rule verifier |
| 4 | A reviewer's signature is checked against the person the row itself is about. Follow-up commit: an entry relabelled for someone else replays as unexplained, as before. | Rule verifier |
| 5 | An entry recorded as not comparable is checked as far as the rows allow; the tool prints every cause. | Rule verifier |
| 6 | An entry the rule could not have written is reported, not a crash. | Rule verifier |
| 7 | `verify_statement` requires the verifier's own lens identity. | Rule verifier |
| 8 | NaN and infinite values are not banded and not accepted as band cuts. | Rule and database verifiers |
| 9 | `verify_chain` reports, and goes on, when a stored cell holds a bare JSON scalar. | Ledger verifier |
| 10 | Test only: the replay's pool holds what the rule gives, not a recorded `binding`. | Mutation run |
| 11 | `COMPLIANCE.md` re-read and restamped; this record. | Doc freshness gate |
| 12 | Evidence floor: `verify_chain` reports a decision written with no observed events on a node whose decisions had carried them (`unevidenced`); enforceable by a named `floor_policy` row for the `evidence` floor. Follow-up commit: a lint fix in the new test. | Owner-approved build |
| 13 | Strictness floor: the decider names the epistemic mode, it is sealed in `output.reasoning_integrity.mode`, and `verify_chain` reports a later, weaker mode with no named release (`downgraded`); enforceable through the `strictness` floor. | Owner-approved build |
| 14 | The replay reads a lens entry from decision rows only. | Retest of steps 3 to 10 |
| 15 | A decision row that names the lens and seals no entry is reported. | Retest |
| 16 | A signed review is not accepted on a row whose own input names no person. | Retest |
| 17 | The offline tool gives a verdict where a broken statement check used to raise. | Retest |
| 18 | `COMPLIANCE.md` restamp for steps 12 to 17; this record extended. | Doc freshness gate |
| 19 | Reviewer revocation: a named `reviewer_revocation` row from which one reviewer's key stops counting for one lens identity, honoured by the live lens (optional `revocation_source`) and by the replay. Earlier sign-offs stand; the casebook is kept. | Owner-approved build |
| 20 | `scripts/record_reviewer_revocation.py`: the command a person runs to revoke, or to show who is revoked. | Owner-approved build |
| 21 | `COMPLIANCE.md` restamp for steps 19 and 20; this record extended. | Doc freshness gate |
| Merge | `main` @ `7ff6d26` merged in (not a numbered step). Two textual conflicts and one semantic one; see "The merge with main". | Owner's chosen order: #161 first |
| 22 | Two tests, no code: a revocation reaches only the counterparty whose lens it names; a statement checked under another counterparty's identity is refused, not raised. | Author, after the merge |
| 23 | `COMPLIANCE.md` note for the merge; this record extended. | Standing rule 6 and 8 |
| 24 | Strictness floor: a refusal that names no mode (the governor failed and the decision failed closed) is neither reported nor allowed to lower the floor. An approval naming no mode is still reported. | Retest 2, D1 |
| 25 | A statement is checked against the unbroken chain from its first row; a selection (decision rows only, or a chain cut at the front) is refused, so a revocation row cannot be left out. | Retest 2, D2 |
| 26 | The revocation command refuses a lens identity that names no counterparty and shows a scoped example; the ledger and the command refuse names with stray spaces. | Retest 2, D3 and D4 |
| 27 | A revocation counts on a lens that declares no reviewer roster. | Retest 2, D5 |
| 28 | A lens name or version containing `:` is refused at validation; the replay refuses an identity that names no counterparty. | Retest 2, D6 and D8 |
| 29 | `verify_statement` reports a counterparty mismatch as a problem instead of raising. | Retest 2, D7 |
| 30 | `verify_chain` on an empty ledger returns every floor key. | Retest 2, D9 |
| 31 | `COMPLIANCE.md` note for steps 24 to 30; this record extended. | Standing rule 6 and 8 |
| 32 | The neutral custodian (`twin_custodian.py`) signs an Equal Footing Statement, with a key of its own, only from the customer's sealed replica entries and only on a customer-signed request (`POST /sign-statement`). | Owner-approved build (item 4); design chosen by the owner |
| 33 | `COMPLIANCE.md` note for step 32; this record extended. | Standing rule 6 and 8 |
| 34 | A chain row that names no `record_kind` is never read as a decision: `statement_payload` refuses it, and the offline tool reports it as INCONSISTENT. Such a row hashes as a base row, which covers no decision columns. | Retest 3, D1 |
| 35 | A malformed statement request (body not an object, replica id not text, malformed signature, decision hash not a string, entries that cannot be read) is a logged refusal, not a 500 or a silent framework 422; the request fields are logged as text only, so a NaN can no longer stop `/audit-log` from being served. | Retest 3, D2, D3, D4 and D9 |
| 36 | The request names a reply key (`reply_pub`, X25519) under the customer's signature, and the statement comes back sealed to it (`sealed_statement`); a refusal names the custodian's own checks (`CustodianRefusal`) or the envelope error, and anything else by its type only. | Retest 3, D5 and D6 |
| 37 | The custodian's keys file is written to a new owner-only file and swapped in with `os.replace`: a failed write keeps the keys already there, and a loose-mode file is replaced by a 0600 one. | Retest 3, D7 and D8 |
| 38 | Custodian and test docstrings corrected on what the customer's signature proves; `COMPLIANCE.md` note for steps 34 to 37; this record extended. | Retest 3 notes; standing rule 6 and 8 |

## Pre-existing tests edited (rule 6)

| Step | Test | Edit |
|---|---|---|
| 1 | `sentinel_os/test_twin_live.py`, helpers `ship()` and `sync()` | Choose the test-only wrapper when a fault is asked for; `TWIN_SHIPPER_ONEROW=1` becomes `--batch 1`. |
| 7 | `Tests/test_equal_footing.py`, helper `_verify` and one direct call | Pass the new required `lens_identity`. |
| 7 | `Tests/test_binding_precedent_first_light.py`, helper `_check` | Pass the new required `lens_identity`. |
| 12 | `Tests/test_floor_policy.py`, `test_the_marker_is_hashed_through_the_one_shared_list` | `KNOWN_FLOORS` now lists the evidence floor. |
| 12 | `Tests/test_floor_policy.py`, three uses of `"evidence"` as the example of an unknown floor name | Now `"no_such_floor"`. |
| 13 | `Tests/test_floor_policy.py`, the same `KNOWN_FLOORS` assertion | Now lists the strictness floor too. |
| 25 | `Tests/test_binding_precedent_first_light.py`, the step 7 `statement_case` fixture and its three tests | They built and checked statements over `_decisions(...)` rows, the input step 25 refuses. They now pass the chain as read (the decision is still its last decision row), count approvals over its decision rows, and the alteration loop skips rows that carry no entry. No assertion changed. |

No other pre-existing test was edited. Step 36 also changed tests that step 32
added on this branch (not pre-existing on `main`): `Tests/test_custodian_statement.py`
signs and sends the new `reply_pub` field and opens the sealed reply where it
read the statement in the clear. No assertion about the statement changed.
Step 38 rewords one of their docstrings (limit 20). One pre-existing test failed during the
run and was not edited: `test_step_4_operator_cannot_write_an_acknowledgment_the_reviewer_did_not_sign`
failed on the first database run after step 4. The test was right; the fix
was changed (the step 4 follow-up commit).

## The merge with main

sentinel_os #161 landed on `main` while this branch was open. It makes
`counterparty_id` a required profile key and puts it in the lens identity
(`regulatory:<counterparty_id>/<name>:<version>`). The merge commit resolved:

- `regulatory_cassettes/binding_precedent.py`: one textual conflict, in the
  `recheck_rows` docstring. Both paragraphs were kept. No code conflicted.
- `COMPLIANCE.md` "Last Updated" line: new stamp `main` @ `7ff6d26`, this
  branch's notes first, then main's line word for word as the previous stamp.
- A semantic conflict: the fixtures of two test files this branch added no
  longer validated. `Tests/test_precedent_replay_attacks.py`: `PROFILE` names
  `counterparty_id` `acme_lending`, and two literal identities carry it.
  `Tests/test_reviewer_revocation.py`: `LENS` carries it. No assertion changed.

Neither file exists on `main`, so these are not rule 6 edits; they are listed
here so that nothing changed by the merge goes unstated. No pre-existing test
was edited by the merge, and no code of this branch needed changing: the
replay, the revocation row and the statement check all take the lens identity
as a whole string, so they follow the counterparty without a change.

## Order of work, stated plainly

The database was in use by the independent check while steps 1 to 9 were
written. Their in-memory tests were run at each step; their database tests
were first run after step 10. That first run found the step 4 failure above
and nothing else.

## Corrections made during the run

- Step 4 broke a pre-existing test and was corrected in a follow-up commit (above).
- The step 12 commit message says "ruff clean". It was not: the result was read through a pipe that hid the exit code. Fixed in the step 12 follow-up commit; gates since are read by exit code.
- Steps 3 to 10 were retested by a fourth verifier that did not write them. It found four further gaps (steps 14 to 17). Its 92 tests, 12 of which failed before those steps, all pass after them.

## Correction to the earlier record

`APPLY_binding_precedent_first_light.md` says a statement "fails after
altering any one of" the rows. That is too wide. `verify_statement` checks a
statement against the lens entries in the decision rows it is given; it does
not recompute row hashes, so removing a non-decision row, or altering a field
outside the lens entry, does not make it fail. Those are caught by the row
check (`twin_custody.verify_rows`, `verify_chain`), which
`tools/verify_precedent.py` runs alongside. The module's own docstring was
already accurate.

## Not independently checked

Steps 3 to 10 were retested by a verifier that did not write them. A second verifier that did not write them then retested steps 12, 13, 14 to 17, 19, 20 and 22 and the merge with #161 (34 attack tests): it found 9 defects, D1 to D9, none of which let a forged acknowledgment past the offline tool on a full export; steps 24 to 30 fix them. Step 32 (the custodian's statement signing) was then retested by a third verifier that did not write it (27 attack tests): it found 9 defects, D1 to D9, none of which let a statement be signed over rows the customer did not submit; steps 34 to 37 fix them. Its file uses the request shape from before step 36; a copy changed only to send and sign `reply_pub` and to open the sealed reply passes all 27 after step 37. Steps 34 to 37 have no other independent check. The retester's files are not committed; their attacks are carried by the new regression tests. Steps 24 to 30 themselves have only their author's tests, plus the retester's file, which passes 33 of its 34 items after them (the 34th stops at its own precondition: it asserts the old, unscoped example is still in the revocation command's help, which step 26 removed). The retester's file is not committed; its attacks are carried by the new regression tests. The revocation row is hashed the way the floor marker is, with the same disclosed deviation from the letter of standing rule 3 (limit 12 below). Revocation has no un-revoke, and a revocation recorded between a decision's check and its write can make an honest row replay as a mismatch (limit 4).

## Known limits, not fixed here

1. The replay trusts what the writer sealed about the case: its bands, its
   outcome, and that a factor was missing or an outcome unrecognised. It
   proves a record follows from itself, not that the recorded facts are the
   true facts. What bounds the writer is the code-hash floor, the
   not-compared counts the tool prints, and `on_not_comparable: block`.
2. With `on_break: block`, `on_not_comparable` still defaults to `flag`, so
   leaving a factor out turns a blocked denial into a flagged one. Set
   `on_not_comparable: block` in any profile that blocks. To be settled
   before blocking is ever enabled.
3. A reviewer's signature covers the person, the banded facts, the outcome
   and the reason, and nothing unique to one decision. A second decision for
   the same person with the same banded facts and outcome can carry it again.
4. Check and write are separate steps: two workers deciding at the same
   moment can each record a decision the other would have made a break. The
   replay reports it afterwards; nothing reports it live. Accepted while the
   lens is watch-only.
5. The first decision sets the bar. A real profile should declare a
   `baseline_bar`.
6. On the live path a malformed stored entry makes the lens raise (it fails
   closed). The tool does not check that decision rows come after the lens
   insertion row.
7. The customer's witness (`twin_custody.verify_rows`) does not evaluate the
   lens floor or the floor marker; only `verify_chain` and the offline tool
   do. A witness still on code from before #157 reports an honest floor
   marker as TAMPERED, so the witness must be upgraded before anyone records
   a marker.
8. A removal row lowers the lens floor for every node on that ledger, and a
   new node name starts with no floor. Sound for one ledger per client; a
   condition for any shared ledger. The same holds for the casebook: one
   lens identity per customer.
9. On contract-path rows, `reason` and `node` are not hashed (true before
   this work). The floor marker's deciding fields are.
10. The repository ratchet is a tripwire for accidental additions, not a
    scan an adversary cannot spell around.
11. Any edit to a governance code module changes every cassette's code hash,
    so a deployment with bound versions must bump them when it takes this.
12. The floor marker's fields are hashed through `CONTRACT_CANONICAL_FIELDS`,
    the existing shared list for contract-path rows, not through `output` or
    `OPTIONAL_HASHED_FIELDS`. No second list and no new column, but by the
    letter of standing rule 3 it is a deviation, disclosed in #157 and again
    here.
13. A revocation names one lens identity, and since #161 the counterparty is
    part of it. Where two counterparties share a ledger, revoking a reviewer
    for one does not revoke them for the other: a compromised key needs one
    revocation row per counterparty lens. `--show` lists one lens at a time.
14. Two counterparties' workers on one node report each other's decisions as
    UNSCREENED under the lens floor, so an enforced lens floor fails an
    honest ledger that two counterparties share (found by retest 2, not
    counted as a defect: limit 8 already makes a shared ledger a condition).
    #161's docstring presents two counterparties on one ledger as supported;
    with an enforced lens floor they are not, on one node.
15. The revocation command refuses an identity that names no counterparty;
    `PostgreSQLLedger.record_reviewer_revocation` itself still accepts any
    trimmed identity string, so a caller that skips the command can record a
    revocation that matches no lens. A misspelt but well-formed identity is
    accepted by both.
16. The statement's link check reads `previous_hash` where a row carries it
    and skips a row that carries none; every export and sealed chain carries
    it. It checks links, not hashes: the rows must still be verified as a
    chain (`verify_chain` or `twin_custody.verify_rows`), as the module says.
17. On a lens with no roster a sign-off is a name; a revocation stops that
    name, not a person who signs under another one.
18. Neither the customer's witness nor the offline tool evaluates the
    evidence or strictness floor (the same kind of gap as limit 7).
19. The custodian vouches for the rows the customer submits, not for the
    true history: rows rewritten and re-sealed before submission are signed
    as they read, and the statement then fails against the true record,
    which the customer's witness holds. It does not check row attestation
    signatures (the witness walk holds those keys). Its state is the
    reference implementation's: file-backed, and replica registration is
    unauthenticated (true before this work; a production custodian fronts
    it with its own customer authentication).
20. Because registration is unauthenticated, the customer's signature on a
    statement request proves only that the requester holds the key
    registered for that replica. Anyone who can reach the custodian, an
    operator included, can register a key of their own and then ask. Step 32
    said "the operator cannot"; step 38 corrects that. Until registration is
    authenticated, that claim holds only as far as the custodian's network
    boundary holds.
21. The custodian puts no cap on a request body's size or on the number of
    entries, and its handling of concurrent requests was not tested beyond
    the lock around the log, the nonces and the keys.
22. `/decrypt` still logs `primary_id` as given, so a refused decrypt
    request carrying NaN there can stop `/audit-log` from being served (true
    before this work; step 35 closes the same hole for `/sign-statement`
    only).

## What the two new floors change, and do not

Neither floor stops anything from being written, and neither changes `ok` until a named person records a `floor_policy` row enforcing it (`scripts/record_floor_policy.py`). One thing does change for new rows: a decision made through the real decider carries one more hashed key, `output.reasoning_integrity.mode`. Rows written before name no mode and raise no floor. To weaken the epistemic mode on purpose while the strictness floor is enforced: record the release, restart, record `enforced` again.

## Gates

Run after step 20, before this record's last commit: full suite 1493 passed, 22 skipped, 0 failed (the 22 skips are the baseline: research mode off and no Census key); ruff exit 0; bandit exit 0. The doc freshness gate is run after this record is committed and reported in the session's phase status.

Run again after steps 34 to 37 (the code of step 38 is docstrings only): full suite 1591 passed, 22 skipped (the baseline), 0 failed; ruff exit 0; bandit exit 0; doc freshness gate exit 0 (FRESH) after step 38 was committed.

Run again after step 32, before step 33's commit: full suite 1574 passed, 22 skipped (the baseline), 0 failed; ruff exit 0; bandit exit 0. The doc freshness gate is run after step 33 is committed.

Run again after steps 24 to 30, before step 31's commit: full suite 1557 passed, 22 skipped (the baseline), 0 failed; ruff exit 0; bandit exit 0. The doc freshness gate is run after step 31 is committed.

Run again after the merge with `main` @ `7ff6d26` and step 22, before step 23's commit: full suite 1541 passed, 22 skipped, 0 failed (the same 22 baseline skips; the count rose because `main` brought #160's and #161's tests and step 22 added two); ruff exit 0; bandit exit 0. The doc freshness gate is run after step 23 is committed and reported in the session's phase status.
