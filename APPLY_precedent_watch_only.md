# Delivery record: the mortgage precedent lens, wired watch-only with placeholder values

Branch `claude/new-session-k4aims`, from `main` @ `2c2546b` (sentinel_os #166). Date: December 4, 2026.

Owner-approved item 2: after Phase 2, wire the Binding Precedent lens watch-only. The owner supplied the rulebook and
chose placeholder values for what is not yet known: counterparty `demo_lender`, two placeholder reviewers with signing
keys required, the baseline 620 / 43% / 97%, a pool limit of 75,000 (about three years at 5,000 to 25,000 decisions a
year), and sample outcome labels in which an approval for less than was asked counts as adverse.

## What watch-only means here

The lens is inserted live, not in the deck's observer mode. An observer-mode lens only reads rows already recorded and
never sees a live decision, so it seals no entry and its casebook would never grow. Live, it seals its entry with each
recorded decision; the rulebook loader refuses any profile that could block (`on_break` and `on_not_comparable` must be
`flag`, `mode` must be `watch_only`), so every finding it raises is a flag. The worker inserts it as
`WatchOnlyPrecedentLens` (step 52), so an error inside it is one more flag (`precedent_check_failed`), never a stopped
decision. Findings are still written to the ledger as disclosures, one row per finding; a ledger that cannot write one
stops the decision, as it stops every write.

## Steps

| Step | What changed |
|---|---|
| 47 | A factor may say a value exactly on a cut joins the band below (`on_cut: "lower"`), so 43% DTI and 97% LTV are inside the baseline. |
| 48 | `shortfall_field`: a favourable outcome whose recorded amount is below the amount asked for counts as adverse; one whose amounts are not both numbers is not comparable. |
| 49 | `rulebooks/mortgage_precedent.placeholder.json` (the owner's rulebook, placeholder values, no keys) and `precedent_rulebook.py`: loads it with a separate reviewer roster, refuses fewer than two reviewers, any mode but watch-only, a blocking action, reviewers inside the rulebook, or an excluded field used as a factor; `keygen` makes a reviewer key pair (private key 0600, never overwritten); `spec` prints the complete lens for `twin_detector.py --lens`. |
| 50 | `sentinel_worker.py`: with `SENTINEL_PRECEDENT_RULEBOOK` and `SENTINEL_PRECEDENT_ROSTER` both set, the lens is inserted live beside (or without) Reg B; neither set changes nothing; one alone, or a refused rulebook, stops the worker at start. A placeholder rulebook is logged as a warning. |
| 51 | Runbook (section 4, "Binding Precedent lens (watch-only)"), `COMPLIANCE.md` note, module docstring, this record. |
| 52 | Retest 5, D1: an exception inside the lens (a failing ledger read) escaped and the decision was not written. `WatchOnlyPrecedentLens` seals no entry and raises a `precedent_check_failed` flag naming the exception type; its content hash is the plain lens's. |
| 53 | Retest 5, D2: attributes override requested values in the decision's input fields, so an attribute `amount` could hide a cut. `DecisionMaterial.requested` keeps the request apart and `shortfall_field` reads the amount asked from it. |
| 54 | Retest 5, D3 to D6: the loader counts distinct reviewer keys and refuses a shared one; `excluded_fields` is required and compared ignoring case and spaces, against factors and the shortfall field; keygen refuses one file for roster and key; the loader validates the name and version the way the deck will. |
| 55 | This record, the runbook and `COMPLIANCE.md` corrected to what the retest showed. |
| 56 | The strictness floor neither reports nor is lowered by a decision recorded below its governance trigger with no governor (output `governed` false, and its hashed input showing an issue count under the trigger); `verify_chain` hands the floor each row's input. The helper step 57 depends on, committed first. |
| 57 | Owner decision: a full approval joins the casebook. A live lens may declare `RECORDS_EVERY_DECISION` and `WatchOnlyPrecedentLens` does; the harness then records a decision below the trigger too, marked `governed` false, approved true (gate outcome pass), with reasoning saying no governor was consulted, and no outcome obligation. |
| 58 | This record, `COMPLIANCE.md`, the runbook and `AUDIT_PLAYBOOK.md` (how to count governed decisions only). |
| 59 | Retest 6, D1: the floor trusted the trigger in the row's own input. The exemption now also needs that trigger to equal the sealed policy's, no model identity and no outcome obligation. |
| 61 | After merging `main` with sentinel_os #168 (which pins each cassette's label to its code hash): steps 53 and 57 changed two shared code-hash surface files, so every kernel cassette's code hash moved. Mortgage 1.0.2 -> 1.0.3, banking 2.0.6 -> 2.0.7, IVR 2.0.9 -> 2.0.10 (none used before in this repo or GSA-815), with the reason in each cassette's version comments and the new hashes in `Tests/test_cassette_version_labels.py`. Behaviour unchanged. |
| 60 | Retest 6, D2, D3, D4, D7: `AUDIT_PLAYBOOK.md` 7.2 and 7.5 and its scope note, `COMPLIANCE.md`'s transparent-logging entry and the lens docstring no longer say a below-trigger decision never leaves a row; D5 and D6 are known limits 11 and 12. |
| 62 | The strictness floor exemption accepts an outcome obligation on a row recorded without a governor when its sealed policy enables the `outcome_obligation` capability and the obligation is a readable maturation declaration; any other obligation still holds the row to the floor. The helper step 63 depends on, committed first. |
| 63 | Owner decision: track every approval. A decision recorded without a governor opens the outcome obligation its cassette declares (`loan_performance@3y` for mortgage), as a governed decision does, so it is owed a 36-month outcome and reaches the cohort sweep. Supersedes the "no outcome obligation" in steps 57 and 59. |
| 64 | This record, `COMPLIANCE.md`, `AUDIT_PLAYBOOK.md` and the runbook. |
| 65 | Retest 7, D1: the exemption accepted any readable obligation, so a row could owe `loan_performance@1s` and pass an enforced floor; when the sealed policy seals `outcome_horizon_days`, the obligation's horizon must equal it. D2: an oversized horizon raised out of the floor; it is now held. |
| 66 | Retest 7, D3 to D5: known limits 13 to 15, the runbook, `AUDIT_PLAYBOOK.md`'s scope note and this record. |
| 67 | Owner decision: the sample population runner sends `credit_score`, `dti_ratio` and `ltv_ratio` as numbers (the CSV holds numbers; the CSV reader returns text), so the lens can band them. |
| 68 | Each recorded governance decision seals `episode_digest`, a full SHA-256 over the episode it judged, in its hashed output; no column is added. The helper step 69 depends on, committed first. |
| 69 | Owner decision (resubmissions, option C): a job whose episode id is recorded with another digest returns `episode_conflict`, which the worker dead-letters (non-retryable, naming the id) instead of acking it as a duplicate; the same content is still acked as already done; a failed digest read is retried. |
| 70 | Known limit 11, `COMPLIANCE.md`, the runbook and this record. |
| 71 | Retest 8, D1 (medium): `POST /submit-decision` enqueues with job id equal to episode id and enqueue deduplicates on it, so while the queue held the id a changed resubmission got 202 "done" and never reached the worker. On a deduped enqueue the intake compares payloads: the same content is echoed as before, other content is 409 `episode_conflict`. |
| 72 | Retest 8, D4: the digest made a library caller's `Decimal`, `date` or `set` attribute fail the write; it now renders such a value as text. |
| 73 | Retest 8, D2, D3, D5 as known limits 16 to 18; known limit 11, the runbook, the worker's outcome table, `COMPLIANCE.md` and this record. |

Step 57 depends on step 56, step 63 on step 62, and step 69 on step 68, each committed first. No step depends on a helper a later step introduces.

## Changes to the owner's rulebook as pasted

1. `policy_bar_lowered` is also an exception reason: the lens requires every bar-moving reason to be an exception
   reason.
2. `policy_bar_raised` is a break reason, not a bar-moving one: a break never binds, and raising the bar is a new
   rulebook version.
3. `withdrawn` and `incomplete` are not declared outcomes, so such a decision is recorded as not comparable and flagged,
   not skipped. The lens has no silent-exclusion list on purpose.
4. The outcome field is `outcome`, the name the mortgage payload uses, not `decision`.

## Pre-existing tests edited (rule 6)

Four by step 61, each only the version label or the recorded hash the step changes, and one by step 63:

- `Tests/test_cassette_version_labels.py`, `RECORDED_CODE_HASHES`: the three labels and their code hashes.
- `Tests/test_mortgage_cassette.py::test_config_identity`: `mortgage:mortgage-v1:1.0.2` -> `1.0.3`.
- `Tests/test_governance_harness.py::test_harness_binds_cassette_on_construction`: the binding row it selects,
  `mortgage:mortgage-v1:1.0.2` -> `1.0.3`.
- `Tests/test_rl_out_of_kernel.py`: `test_ivr_version_label_is_new` `2.0.9` -> `2.0.10`, and
  `test_banking_version_label_is_new` `2.0.6` -> `2.0.7`.
- `Tests/test_precedent_records_every_decision.py::test_a_full_approval_is_recorded_as_not_governed_and_becomes_precedent`
  (step 63): the stored `outcome_obligation` it asserts, `None` -> `loan_performance@3y`.

No other pre-existing test was edited. New tests: `Tests/test_binding_precedent_on_cut.py` (step 47), `Tests/test_binding_precedent_shortfall.py`
(step 48), `Tests/test_precedent_rulebook.py` (step 49), `Tests/test_worker_precedent_watch_only.py` (step 50, on a
real ledger through the worker's own payload parser and deck builder). Each step's tests fail with its code change
undone.

## Known limits

1. Resolved by owner decision in steps 56 and 57: while this lens is inserted every decision it screens is recorded,
   so a full approval joins the casebook. Such a row is marked `governed` false: no governor was consulted, its gate
   outcome reads pass, and (step 63, owner decision) it opens the cassette's outcome obligation like a governed
   decision, so the 36-month loan-performance tracking and the cohort sweep cover every recorded approval. Loan
   results must be fed back for those loans too, or their obligations age into overdue. A governance decision row no longer always means a governor was
   consulted; counts of governed decisions, the approval rate and the trigger check must filter these out
   (`AUDIT_PLAYBOOK.md` 7.2 and 7.5). The ledger grows by one decision row per screened decision (5,000 to 25,000 a
   year at the stated volume), plus that decision's observed-event rows on the worker path, where events are required.
11. Dedup is by episode id, so once a decision is recorded, a later submission under the same id (say, the same
    application resubmitted with a cut) is never governed. Since steps 69 and 71 it is refused out loud: while the
    queue holds that id, `POST /submit-decision` answers 409 `episode_conflict`; after that, the worker dead-letters
    it as `episode_conflict`. A row written before step 68 sealed no digest, so a changed resubmission against it
    still reads as a duplicate. Since step 81 (`APPLY_outcomes_and_blocking.md`), a changed decision declared as
    `"correction": true` is recorded as replacing the first; undeclared, it still needs a new episode id.
12. For a decision recorded without a governor the worker's job result says `governance_approved` false (no governor
    approved it), while its row seals `approved` true and the gate outcome pass (the gate let it through). Both are
    true; read `governed` false on the row to tell them apart.
13. Nothing checks that a recorded decision owes its outcome: on a cassette that declares outcome obligations, a row
    written with no obligation, governed or not, verifies clean and derives none, so "track every approval" cannot be
    checked from the rows alone (retest 7, D3, low; true before step 63 for governed rows too). Addressed by step 76
    (`APPLY_outcomes_and_blocking.md`): `verify_chain` reports such a row under `unobligated`.
14. The cohort sweep cannot tell governed from ungoverned decisions: with the lens inserted, below-trigger approvals
    join the same domain and obligation-kind cohort, and nothing on the obligation or the cohort review says which is
    which, so reviews with and without the lens cover different populations under one key (retest 7, D4, low).
    Step 77 (`APPLY_outcomes_and_blocking.md`) records each review's `governance_split`; the findings are not split.
15. The floor ties a below-trigger row's obligation to the horizon its sealed policy seals (`outcome_horizon_days`),
    not to its kind, which no policy seals: `other_kind@3y` on a mortgage row is still exempt. A cassette that seals
    no horizon is checked only for a readable declaration.
16. The episode digest covers the judged episode, not every byte of its events: a resubmission whose events differ
    only in what the episode does not keep (`observed_at`, versions, a field a later event overwrites) is a
    duplicate, and only the first stream's events are recorded. The judged episode, and so the decision, is the same
    (retest 8, D2, low).
17. Two workers handed different content under the same new episode id at once (only possible under different job
    ids, since the queue deduplicates on job id) can both record it: there is no unique index on episode id (retest
    8, D3, low; true before step 69).
18. The digest is over the episode as written, so the same decision spelled differently (300000 and 300000.0, or
    other Unicode forms) is a conflict, not a duplicate, and the digest carries no version: a change to what it
    covers would make a redelivery across that deploy a false conflict, dead-lettered with nothing lost or written
    twice (retest 8, D5, low).
2. Factors must arrive as numbers in the payload's `attributes` or `requested` (`credit_score`, `dti_ratio`,
   `ltv_ratio`). A value
   sent as text, or a missing one, is not comparable and is flagged as `missing_factor:<name>`. The sample population
   runner (`run_mortgage_population.py`) sent two of them as text and no `ltv_ratio`; since step 67 it sends all three
   as numbers. It still does not insert the deck.
3. Every value marked placeholder is a stand-in. Real values, or any change to the roster, are a new lens version: the
   same version with other content is refused at insertion, and a new version starts an empty casebook.
4. Check and write are not one transaction, so two workers can each pass a check the other would have changed (R4,
   accepted while watch-only; the replay reports it after the fact). Each worker builds its own index from the rows.
5. The pool limit is a lifetime cap: after 75,000 comparable decisions every further one is not comparable and flagged
   until a new version is inserted.
6. The lens proves the bar was applied evenly to the record as submitted, not that the submitted facts were true.
7. Reg B and this lens were retested side by side: no cross-lens finding blocked a decision and every precedent
   finding was a flag. That is one retest, not a proof for every finding Reg B can raise.
8. A decision the lens could not check (step 52) seals no entry, so the replay and the customer's witness report its row
   as named by the lens with nothing sealed: a transient read failure becomes a permanent finding on that row. That is
   deliberate (the decision was not held to the record), and it is noisy.
9. The roster check accepts any 32 bytes as a key, so a reviewer's private key pasted into the roster by mistake is
   accepted and then printed by `spec` (retest 5, D7, low; not fixed: the two cannot be told apart by format). Only
   `keygen` should write the roster.
10. A rulebook change outside the lens (`excluded_fields`, `placeholder`) is not refused at insertion: it is not part
    of what the deck seals.

## Independent check

Steps 47 to 51 were retested by a verifier that did not write them (91 attack tests, on a real ledger through the
worker path): it found 7 defects, D1 to D7. D1 (high) broke the watch-only claim: an error inside the lens stopped the
decision being recorded. D2, D3 (medium) and D4 to D6 (low) are fixed in steps 53 and 54; D7 (low) is known limit 9.
On step 54 its file gives 81 passed and 10 failed: nine are its `test_DEFECT_*` tests, which assert each defect as it
was and now fail because it is gone; the tenth used an empty `excluded_fields`, which step 54 now refuses (its point
is known limit 10). It held, by test: every finding a flag, the casebook growing across two workers on one ledger, the
replay and witness agreeing with the live lens, tampering caught, and the worker refusing half a configuration.
Steps 52 to 55 have no other independent check. The retester's file is not committed; its attacks are carried by the
new regression tests.

## Gates

Steps 56 to 58 are covered by the gates in the follow-up below. Run on step 55 (`957048a`), with nothing else running: full suite 1710 passed, 22 skipped (the baseline: research mode
off and no Census key), 0 failed; ruff exit 0; bandit exit 0; doc freshness gate exit 0 (FRESH).

## Independent check of steps 56 and 57

Retested by a verifier that did not write them (28 attack tests on a real ledger, including the full worker job path
with events, redelivery, a conservation-boundary refusal and an exported chain through the offline tool): 7 findings.
D1 (medium, a governed approval could claim it was not governed with a forged input trigger) is fixed in step 59; D2
to D4 and D7 (stale documentation and audit queries) in step 60; D5 and D6 (low) are known limits 11 and 12. It held,
by test: nothing changes without a recording lens, every consumer it could find treats the row as not governed, the
casebook holds full approvals, and the replay, the witness and the offline tool agree with the live entries. After
step 59 its file gives 26 passed and 2 failed: its D1 test, because the defect is gone, and one that built a row with
no sealed policy, which the floor now requires. Steps 59 and 60 have no other independent check.

Steps 56 to 61, run on step 61 (`9853210`, after merging `main` with sentinel_os #168), with nothing else running: full
suite 1755 passed, 22 skipped (the same baseline), 0 failed, including all of `test_twin_live.py`; ruff exit 0; bandit
exit 0; doc freshness gate exit 0 (FRESH). An earlier run on step 60 had 15 `test_twin_live.py` failures, all "service
never became healthy": the receiver runs as another OS user and could not reach the test interpreter because a
scratch directory of this environment had lost its search permission. That run's other 1712 tests passed, and CI ran
the file clean on step 57.

## Independent check of steps 62 and 63

Retested by a verifier that did not write them (41 attack tests, pure and on a real ledger, with the witness and the
supersession and cohort paths): no high or medium finding; no governed decision escapes the floor through the relaxed
obligation check. D1 and D2 (low) are fixed in step 65; D3 and D4 (low) are known limits 13 and 14; D5 (docs) is fixed
in steps 65 and 66. It held, by test: malformed capabilities, unreadable obligations and every other sign that a
governor ran still hold a row to the floor; every recorded decision derives exactly one obligation; supersession can
abandon an ungoverned decision's obligation; no consumer reads an obligation as proof a governor ran. After step 65
its file gives 36 passed and 5 failed: the five `test_DEFECT_*` tests for D1 and D2, because those defects are gone.
Steps 65 and 66 have no other independent check.

Dry run (owner decision, not committed): the 10,000 sample mortgages through the harness with this lens and Reg B as
the worker inserts them, placeholder rulebook, two placeholder reviewers, in a separate test database, with the three
factors sent as numbers. 5,715 recorded without a governor and 4,285 governed; 7,160 consistent, 1,591 unexplained
breaks (966 denials, 625 cuts), 1,249 unexplained exceptions, none not comparable; every decision owes its 3-year
outcome; the chain verifies. The data is synthetic, so the counts measure review load, not fairness.

## Independent check of steps 68 and 69

Retested by a verifier that did not write them (15 attack tests, on a real ledger and a real Redis queue, through the
production wiring with the precedent deck and required events): D1 (medium, the intake answered "done" to a changed
resubmission, so the worker's check never ran) is fixed in step 71; D4 (low, a library caller's non-JSON attribute
failed the write) in step 72; D2, D3 and D5 (low) are known limits 16 to 18. It held, by test: a redelivery, including
across a crash between commit and ack on a real queue, is a duplicate with one row; the digest survives the queue's
JSON round trip for awkward values; a changed amount, attribute or event source is a conflict; the digest is hashed
and an edit to it is caught as tampering; the replay, witness, floors, conservation boundary and cassette labels pass
on rows that carry it. After step 72 its file gives 11 passed and 4 failed: its D1 and D4 gap tests, because those
gaps are gone. Steps 71 to 73 have no other independent check.
