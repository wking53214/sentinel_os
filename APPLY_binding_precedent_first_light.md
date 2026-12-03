# Delivery record: Binding Precedent first light, with the lens floor

Branch `claude/new-session-k4aims`. RACE campaign SENTINEL-WARP, Phase 1, limited by the owner on 2026-12-03 to the first light
of Binding Precedent with the lens floor, on a branch, with no enforcement.

Binding Precedent holds each decision to the decisions recorded before it. A lens declares, before any decision is checked,
which factors count, which direction is stronger and how each is banded. A denial for a case at least as strong as an approved
precedent is a break. An approval for a case no stronger than a refused precedent is an exception. Neither can be recorded
without a disclosed finding, and each person can be given a signed statement that anyone holding the rows can recheck.

## Steps
1. `regulatory_cassettes/binding_precedent.py`: the rule as pure functions (`profile_violations`, `bands_for`, `outcome_of`,
   `evaluate`, `why_text`), the lens `BindingPrecedentLens` (a `RegulatoryCassette`), the pool read from recorded rows
   (`precedents_from_rows`, `ledger_rows_source`) and the replay (`recheck_rows`). Only consistent decisions and acknowledged
   bar-moving exceptions become precedent, so one unexplained decision cannot move the bar. Helper for steps 2 to 5, committed
   first.
2. `regulatory_deck.py` and `governance_harness.py`: `RegulatoryDeck.judge` returns one entry per live lens (`GovernedJudgment`
   gains `annotations`, last and defaulted). The harness writes it into the decision row's hashed `output` under `live_lenses`
   whenever a deck judged the episode. A lens may offer a read-only `annotate(material)`; a lens without one is named with
   `None`.
3. `governance/lens_floor.py`, `governance/ledger_postgres.py`, `scripts/verify_ledger.py`: the lens floor. Once a node's
   decisions have been screened by a live lens, a later decision for that node without it is UNSCREENED unless a
   `regulatory_cassette_removed` row naming who removed it sits between them. `verify_chain` returns these rows under a new
   `unscreened` key and the audit script prints them.
4. `equal_footing.py`: `build_statement` and `verify_statement`. The Equal Footing Statement for one decision, signed with
   Ed25519 through `twin_custody.sign`. `binding_precedent.py` gains `at_least_as_strong()`, a public wrapper over the comparison
   the rule already used.
5. `Tests/test_binding_precedent_first_light.py`: the eight first-light steps, run once on a real PostgreSQL ledger. Also a fix
   to a step 1 helper that this run found: `why_text()` now names factors in sorted order, so the sentence built from a row read
   back from the ledger matches the one given at decision time.
6. This note.

## First light result
All eight steps pass on the real write path (PostgreSQL 16, immutability script applied, real deck and harness, mortgage
cassette, attestation enforced with the suite's test key).

| Step | What was done | What was shown |
|---|---|---|
| 1 | Lens inserted, four banded factors, block mode | Insertion row carries the lens content hash before any decision row exists |
| 2 | 200 decisions under one monotone rule (52 approved, 148 denied, 136 distinct band vectors) | Zero findings, zero disclosure rows, every entry `consistent` |
| 3 | Denial for the strongest possible case | One disclosure row citing P's hash; blocked; decision row count unchanged |
| 4 | Same case with reason `fraud_indicator` and a named reviewer | Disclosure row, then a decision row carrying `break_acknowledged`, the reason and the reviewer |
| 5 | On a copy: delete P; alter P in place; alter P and re-seal every later hash | Replay fails in each case. Witness row check fails for the in-place edit. Detector reports EXTRA for the deletion and DIVERGE from P onward for the re-sealed chain, which verifies on its own |
| 6 | Same version, one factor removed, on a new boot | Refused by the existing binding tripwire; nothing written; unchanged lens still accepted |
| 7 | Statement for the denied case of step 4 | Verifies with the public key only; fails after removing any one of the 201 rows and after altering any one of them |
| 8 | New boot with no deck records a decision; then a removal row; then another decision | First row reported UNSCREENED; row after the removal not reported |

## Deviations from the Phase 0 plan
- **Lens floor is a report, not a chain violation.** Addendum A of the Phase 0 record said the verifier would report an
  unscreened decision as a violation. The first version did that. In the full suite it made the pre-existing
  `Tests/test_governance_harness_stress.py::test_concurrent_ledger_writes_from_multiple_harnesses_at_volume` fail, because the
  suite shares one database and earlier tests leave lens-screened mortgage rows behind with no removal. The test was not
  edited. `verify_chain` now returns the rows under `unscreened` and leaves `ok`, `violations`, strict mode and the audit
  script's exit code as they were. This also fits the "no enforcement" limit. Turning the report into a violation needs a
  recorded act on the chain, the way an `attestation_policy` row turns on UNATTESTED. That marker is the generic floor marker
  the owner has held for later design.
- **Twin receiver not run.** Step 5 uses `twin_detector.run_detection` and `twin_custody.verify_rows` against an in-memory
  honest copy of the rows. The receiver service, the shipper and encrypted envelopes are not exercised.
- **Baseline bar is optional, not derived from the cassette.** Phase 0 said the bar starts from the cassette's written policy.
  The profile accepts an optional `baseline_bar` and the rule honours it (unit tested). First light runs without one.
- **Reviewer is a string in the episode**, not a human-selection ledger row. The reason and reviewer arrive in the episode's
  attributes under the profile's `review_field`.

## Behaviour that changes on existing paths
- A governed decision judged through a `RegulatoryDeck` now has `live_lenses` in its hashed `output`. This includes the
  worker's CFPB path: its rows gain `{"regulatory:cfpb-ecoa-reg-b:1.0.0": null}`. Rows written before this change are untouched
  and verify as before. Without a deck the row and the `_write_decision` call are exactly what they were.
- `verify_chain` returns one more key, `unscreened`. `scripts/verify_ledger.py` prints those rows with a `?` prefix.
- `GovernedJudgment` has one more field, defaulted.

## Existing tests edited
None.

## Tests added
105, all passing.
- 49 in `Tests/test_binding_precedent.py` (no database)
- 5 in `Tests/test_decision_row_names_live_lenses.py`
- 15 in `Tests/test_lens_floor.py`
- 20 in `Tests/test_equal_footing.py` (no database)
- 16 in `Tests/test_binding_precedent_first_light.py`

Full suite at the end (`python -m pytest . ../tools` from `sentinel_os/`): 1341 passed, 22 skipped, 0 failed. Before this
branch: 1236 passed, 22 skipped. The 22 skips are the same ones, unrelated to this work. `ruff==0.15.22 check .` and
`bandit==1.9.4 -r . -c bandit.yaml` are clean.

## Not touched
No ledger column. No `OPTIONAL_HASHED_FIELDS` entry. No hard-coded key: the statement key is the caller's, and the tests
generate a pair per run. No truncated hash. The lens is not in `regulatory_cassettes.LENSES` and `sentinel_worker.py` is
unchanged, so no worker inserts it and nothing is blocked outside the first-light test.

## Known limits
- The banded facts are the caller's claims. This proves the bar was applied evenly to the record, not that the record is true.
- Sentinel writes a decision row only for governed episodes, so only those enter the pool. A blocked break leaves a disclosure
  row and no decision row.
- The check in `judge` and the row write are not one transaction. Two concurrent decisions can each pass a check the other
  would have changed. `recheck_rows` is the authority and reports it afterwards.
- The pool is read through `get_decisions(limit=pool_limit)`, a full read per decision. It is a window, not an index: past
  `pool_limit` decisions the oldest precedent drops out silently and the replay disagrees. Production needs an indexed bar.
- The pool is scoped by lens identity only, across nodes and customers. Per-customer pools need the customer cassette lock.
- The statement is checked against rows; the rows must be verified separately (`verify_chain`, or the customer's copy through
  `twin_custody.verify_rows`). The witness side was not extended to run the replay or the lens floor itself.
- The statement signer in first light is a key generated by the test. Who holds that key in production is undecided, and it
  must not be the operator alone.
- Lens floor: a lens version change counts as a removal of the old version and is owed a removal row. A deployment that runs
  two harnesses for one node, one with a deck and one without, will see every unscreened row reported.
