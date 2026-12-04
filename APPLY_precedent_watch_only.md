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

No step depends on a helper a later step introduces.

## Changes to the owner's rulebook as pasted

1. `policy_bar_lowered` is also an exception reason: the lens requires every bar-moving reason to be an exception
   reason.
2. `policy_bar_raised` is a break reason, not a bar-moving one: a break never binds, and raising the bar is a new
   rulebook version.
3. `withdrawn` and `incomplete` are not declared outcomes, so such a decision is recorded as not comparable and flagged,
   not skipped. The lens has no silent-exclusion list on purpose.
4. The outcome field is `outcome`, the name the mortgage payload uses, not `decision`.

## Pre-existing tests edited (rule 6)

None. New tests: `Tests/test_binding_precedent_on_cut.py` (step 47), `Tests/test_binding_precedent_shortfall.py`
(step 48), `Tests/test_precedent_rulebook.py` (step 49), `Tests/test_worker_precedent_watch_only.py` (step 50, on a
real ledger through the worker's own payload parser and deck builder). Each step's tests fail with its code change
undone.

## Known limits

1. Only recorded decisions become precedent, and the harness records only governed ones (issue count at or above the
   cassette's trigger). A full approval of what was asked has no mismatch, is screened and flagged if it departs, but is
   never written, so it never joins the casebook. With the mortgage cassette the casebook holds denials and cut
   approvals; favourable precedent comes only from the baseline, so a denial is held to the baseline and not to
   earlier approvals. This is an owner decision, raised separately.
2. Factors must arrive as numbers in the payload's `attributes` or `requested` (`credit_score`, `dti_ratio`,
   `ltv_ratio`). A value
   sent as text, or a missing one, is not comparable and is flagged as `missing_factor:<name>`. The sample population
   runner (`run_mortgage_population.py`) sends two of them as text and no `ltv_ratio`; it does not use the deck and is
   unchanged.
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

Run on step 55 (`957048a`), with nothing else running: full suite 1710 passed, 22 skipped (the baseline: research mode
off and no Census key), 0 failed; ruff exit 0; bandit exit 0; doc freshness gate exit 0 (FRESH).
