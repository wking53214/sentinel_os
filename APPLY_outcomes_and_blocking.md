# Outcome results, proof of obligations, blocking prerequisites and linked corrections

Owner decisions of December 9, 2026, after #173 merged. Every value about a live customer stays a placeholder: there is
no customer yet. Builds on `APPLY_precedent_watch_only.md` (steps 47 to 73), whose known limits these steps address.

## Steps

| Step | What changed |
|---|---|
| 74 | `loan_results.py`: closes loan outcome obligations on the twin from a servicing results CSV. Only an open obligation with a resolution the cassette classifies is written, with an explicit provenance; every other row is reported with why; a re-run writes nothing new. |
| 75 | The operations runbook's "Loan results and the outcome schedule" (the importer and an ordered schedule for sync, derive, supersession, import and sweep), `COMPLIANCE.md`'s sweep entry, this record. |
| 76 | Proof that follow-ups are opened (known limit 13 of `APPLY_precedent_watch_only.md`): `verify_chain` reports, under a new `unobligated` key, a decision whose sealed policy enables outcome obligations but which records none (`governance/obligation_coverage.py`). A report, never a violation. |
| 77 | Governed and ungoverned in the fairness sweep (known limit 14): each cohort review carries `governance_split`, how many resolved obligations came from a governed decision, an ungoverned one, or one not found on the ledger. The twin stores it and hashes it into the review only when present. |
| 78 | Blocking prerequisite R2: `on_not_comparable` defaults to the profile's `on_break`, and a profile that blocks breaks but flags not-comparable decisions is refused, so leaving a factor out no longer turns a blocked denial into a flagged one. |
| 79 | Blocking prerequisite R3: a valid reviewer signature already recorded on an earlier entry is refused as `signature_reused`, live and in the replay. |
| 80 | Helper for step 81, committed first: `GovernanceHarness.process` seals an optional `replaces_hash`; the ledger names the newest decision under an episode id (`latest_episode_decision_hash`). |
| 81 | Linked corrections (option D): a changed resubmission whose payload says `"correction": true` is recorded as a new decision replacing the newest one under its episode id (`replaces_hash`), so `obligation_supersession.py` abandons the old loan's obligation; without it, still `episode_conflict`. The intake queues a declared correction under its own job id. |
| 82 | The precedent casebook counts only the newest decision per case: a correction is judged without the decision it replaces, and later decisions are not held to a replaced one. Live lens, replay, witness and `equal_footing.py` agree. |
| 83 | `loan_results.py` treats a replaced decision as no longer in force, so a corrected loan's result closes the correction's obligation. |
| 84 | Retest 9, D1: an oversized sealed `outcome_horizon_days` is held to the strictness floor instead of raising out of it. |
| 85 | Retest 9, D2: `scripts/record_reviewer_revocation.py --roster FILE` refuses a name the roster does not declare; without it the command says the name was not checked. |
| 86 | Retest 9, D4 and D5: a mapping key JSON cannot write no longer fails the decision's write (every key digests as text, unchanged for keys JSON could write); `_digest_text`'s docstring no longer overclaims. |
| 87 | Retest 9, D6: a factor cell that is not a number is left out of that decision instead of ending the sample run. |
| 88 | `scripts/verify_ledger.py` prints the `unobligated` report as `?` lines, like the other reports. |
| 89 | Docs: this record, `COMPLIANCE.md`, the runbook, `APPLY_precedent_watch_only.md`'s known limits 11, 13 and 14. |
| 90 | Retest 10, D1 and D4: a correction is judged against the pool that still holds the decision it replaces (so it cannot erase a binding precedent, or reuse that decision's review signature), and replaces it only afterwards; a signature stays used after its decision is replaced. Live lens, replay and `equal_footing.py` agree. Supersedes step 82's "judged without the decision it replaces". |
| 91 | Retest 10, D3: the replay rescans the pool only for a correction, not for every decision. |
| 92 | Retest 10, D5: a declared correction is compared with the newest decision under its id only, so a change back to earlier content, or a correction of a decision that sealed no digest, is recorded instead of acked as a duplicate. |
| 93 | Retest 10, D2: a correction that re-sends an event id already recorded is refused before the write as `correction_events_recorded` (non-retryable, naming the ids), instead of failing the unique event index, being retried and dead-lettered without a reason. |
| 94 | Retest 10, D6: a loan result already recorded against a decision a correction replaced is not recorded again against the correction: the same result is `already_resolved`, another a conflict. |
| 95 | Retest 10, D8: the episode digest uses plain JSON as before step 86 and falls back to text keys only when JSON cannot write or sort them, so int-keyed episodes keep their sealed digest and 1 and `"1"` stay apart wherever they could. |
| 96 | Retest 10, D10: `loan_results.decide`'s docstring says only `replaces_hash` takes a decision out of force (an Item 6 supersession is its own row and is not read). |
| 97 | Docs: this record, `COMPLIANCE.md`, the runbook. |
| 98 | Retest 11, D1: a row the lens cannot compare replaces nothing in the pool, so a declared correction that leaves a factor out no longer takes the decision it corrects out of precedent. Live lens, replay, `precedents_from_rows` and `equal_footing.py` agree. |
| 99 | Retest 11, D3: a declared correction whose content matches an earlier decision under its id and whose events are all that decision's own is a late redelivery, acked as a duplicate instead of dead-lettered as `correction_events_recorded`. |
| 100 | Docs: this record, `COMPLIANCE.md`, the runbook. |

## Pre-existing tests edited (rule 6)

- Step 76: `Tests/test_empty_ledger_anchor.py`, the expected empty `verify_chain` report gains `"unobligated": []`.
  Nothing else in it changed.
- Step 90: `Tests/test_precedent_newest_per_case.py`, the correction test now expects the correction judged against
  the original (`break_unexplained`, the original in `against`, `pool_size` 1) instead of without it; its name and
  docstring were changed to say so. Nothing else in it changed.

## Known limits

1. `loan_results.py` posts unsigned transitions, the same posture as `obligation_supersession.py`; the transition
   endpoint accepts an optional customer signature that neither sends.
2. Nothing in this repository schedules the importer or the sweep; the runbook's schedule is a recommendation.
3. The `unobligated` report is `verify_chain`'s only; the independent witness (`witness_checks.check_rows`) does not
   yet check obligation coverage.
4. `governance_split` counts the populations; it does not split the findings. A review still tests governed and
   ungoverned decisions together under one (domain, obligation kind) key.
5. A correction must be declared (`"correction": true`, the boolean). It replaces the newest decision under its
   episode id; two corrections of the same id processed at once could both name the same one. If a correction is
   processed before the decision it corrects (only when both are queued together), it is recorded as an ordinary
   decision and the original is then refused as `episode_conflict`.
6. A correction recorded under the same episode id carries a new obligation. Its old one is abandoned only when
   `obligation_supersession.py` runs (see the runbook's schedule).
7. The precedent replay finds a correction taken out of the chain (later rows no longer follow), but not an
   original taken out: nothing later depends on it. `verify_chain`'s hash links find that.
8. `--roster` checks a name against the operator's roster file, which the ledger does not seal by name (it seals
   the roster's hash inside the lens content). A different file passes the check.
9. R2 and R3 are prerequisites for blocking, not blocking itself: the shipped rulebook stays watch-only and refuses
   `block`. R4 is still open.
10. Retest 9, D3: a revocation recorded while a decision is being judged lands before that decision on the chain;
    the live entry says acknowledged, the replay says revoked, and the replay reports the honest chain as
    inconsistent. Nothing escapes (the opposite order cannot happen); the same family as known limit 4 of
    `APPLY_precedent_watch_only.md` (check and write are not one transaction).
11. Retest 9, D7: the intake compares whole payloads and the worker compares episode digests, so a retry that differs
    only in an event timestamp or an extra client field is 409 while the queue holds its id and a duplicate after.
    The stricter direction; nothing escapes.
12. Retest 9, D5: the digest's text form is not distinct from a string (`Decimal("300000")` digests as `"300000"`)
    and is not stable for an object whose text is its default repr. Library callers only.
13. Retest 10, D7: the casebook replaces a decision by episode id (the newest per case), not by following
    `replaces_hash`. The two agree for every row the worker writes; a library caller writing its own rows could
    make them differ.
14. Retest 10, D9: an equal-footing statement's `not_comparable` counts every earlier row the lens could not
    compare, replaced ones included, while `compared` counts the newest per case. Kept as is so statements already
    issued still verify.
15. Step 94: when a loan resolved before its decision was corrected, the correction's obligation is left open and
    falls overdue; the loan's result stands on the replaced decision. A person decides what that obligation becomes.
16. Step 93: the event id lookup and the write are not one transaction. An id recorded by another job in between is
    still refused by the unique index, as before step 93 (retried, then dead-lettered).
17. Retest 11, D2: a reviewer's signature over the same case, bands, outcome and reason is the same bytes every time
    (Ed25519 is deterministic and the signed payload has no nonce), so it is refused as `signature_reused` on a
    correction that changes only something outside the bands. Another reviewer, or another reason, signs it. Kept:
    it is the strict direction, and `Tests/test_precedent_correction_judged.py` asserts it.
18. Retest 11, D3, without events: a declared correction carrying no events cannot be told from a late redelivery
    of an earlier one (retest 10, D5 needs the first reading), so a late redelivery of an eventless correction is
    recorded again and reverts the decision in force. With events, which the production intake requires, step 99
    tells them apart.
19. Retest 11, D4: a correction recorded under step 82's rule (judged without its own earlier decision) no longer
    rechecks under step 90's. Steps 82 to 89 were never merged, so only a ledger built from this branch between
    them could hold one.

## Independent retests

- Retest 9 (December 9, 2026, at `75237d6`, before steps 74 onward): evidence floor, strictness floor, floor
  policy, reviewer revocation, and steps 65 to 67 and 71 to 73. 38 tests: 29 properties held, 7 defects, all low or
  informational, none letting a decision past an enforced floor. D1, D2, D4 and D6 fixed in steps 84 to 87, D5's
  docstring in step 86; D3, D5 and D7 recorded as known limits 10 to 12.
- Retest 10 (December 9, 2026, at `a765ea0`): steps 74 to 88. 10 defects, none letting a decision past an enforced
  floor: D1 (a correction could reuse a review signature, medium), D2 (a correction re-sending an event id was
  retried then dead-lettered without a reason, medium), D3 (quadratic replay rescan, medium), D4 (a correction
  erased a binding precedent, medium), D5 (a correction back to earlier content was acked as a duplicate,
  low-medium), D6 (one loan could carry two resolved results, low), D7, D8 and D9 (low), D10 (informational). D1 and
  D4 fixed in step 90, D3 in 91, D5 in 92, D2 in 93, D6 in 94, D8 in 95, D10 in 96; D7 and D9 recorded as known
  limits 13 and 14.
- Retest 11 (December 9, 2026, at `effe686`): steps 90 to 96. 88 probes, 4 defects and 1 compatibility note, none
  letting a decision past an enforced block: D1 (a not-comparable correction removed a binding precedent,
  medium-low) fixed in step 98; D3 (a late redelivery of an earlier correction was not acked, low) fixed in step 99
  for corrections with events; D2, D3 without events and D4 recorded as known limits 17 to 19. Every property it
  confirmed for steps 90 to 96 still holds after steps 98 and 99.
- Steps 98 and 99 have been checked against retest 11's own probes only.
