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

Steps 7 to 14 were authorized by the owner on 2026-12-04, from a list of open items: keep the lens floor a report and build the
floor marker; build the authenticated reviewer, the missing-factor finding and the indexed bar; close ratchet gaps 2 and 5; add
the witness replay and the documents.

7. `binding_precedent.py`: a decision that cannot be compared is a finding. A case that leaves out a declared factor, or records
   an outcome the profile does not declare, used to pass in silence. `review` now returns `precedent_not_comparable` naming the
   cause, with the profile's optional `on_not_comparable` action ("flag" by default, or "block"). `comparability(rows, identity)`
   counts screened, compared and not-compared decisions by cause. The statement counts earlier decisions that were not compared.
8. `binding_precedent.py`: the indexed bar. `PrecedentIndex` holds every comparable entry and the two frontiers (weakest binding
   approvals, strongest binding refusals), is built once from the record and then reads only rows it has not seen. `pool_limit`
   is now a loud limit: at the limit each further decision is recorded as not comparable (`pool_limit_reached`) and no precedent
   drops out. `annotate` and the `review` that follows are one assessment and one read.
9. `binding_precedent.py`, `equal_footing.py`: the authenticated reviewer. A profile may declare `reviewers` (name to Ed25519
   public key). With a roster, a break or exception is acknowledged only by a listed reason from a declared reviewer whose
   signature over this case (lens identity, subject, bands, outcome, reason) verifies. The signature is recorded in the entry,
   so the replay and the statement check who acknowledged it from the row alone. A refused review is disclosed with its cause. A
   profile with `on_break: "block"` must declare reviewers. Without a roster the reviewer is a name, as before.
10. `governance/floor_policy.py`, `governance/lens_floor.py`, `governance/ledger_postgres.py`, `canonical_fields.py`: the floor
    marker. A `floor_policy` row records that a floor is `enforced` or only at `report` from that row forward, and who decided
    (`PostgreSQLLedger.record_floor_policy`). For the lens floor, an unscreened decision after an `enforced` row is a violation
    in `verify_chain`; one before it stays under `unscreened`. A later `report` row releases it. A row that names no one changes
    nothing. Nothing writes the marker at boot.
11. `governance/ledger_postgres.py`: the code-hash floor (ratchet gap 2). Once a cassette version is bound with a code hash,
    `bind_cassette_version` refuses a later load that presents none, the same conflict as a different hash.
12. `Tests/test_repository_ratchets.py` and its baseline: repository ratchets (gap 5). Every test skip site (26) and every test,
    fault-injection or override switch in a production module (5) is recorded; a new one fails, and so does a recorded one that
    is gone. Nothing is removed by this step.
13. `tools/verify_precedent.py`, `AUDIT_PLAYBOOK.md`, `README.md`, `COMPLIANCE.md`: the witness-side replay. From a ledger
    export and the lens as declared, with no database, it checks the lens against the content hash recorded at insertion,
    re-runs the rule over the rows, reads the lens floor and its markers, and can check a statement against a pinned key. It
    prints `CONSISTENT` or `INCONSISTENT`. The playbook gains checks 7.9 and 7.10.
14. This note, extended.

One commit on this branch is not a numbered step of this run: `88b1828`, titled "Step 7: re-verify COMPLIANCE.md", pushed by
another session on 2026-12-04 to fix the document freshness gate after step 6. It changes one line of `COMPLIANCE.md`. It was
merged, not overwritten; step 13 had rewritten the same line, and the merge keeps step 13's note with that commit's list of
re-read claims.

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
The first and fourth entries below were true at step 6. Steps 10 and 9 have since changed them; see "Deviations in steps 7 to
13".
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

## Deviations in steps 7 to 13
- **The reviewer is authenticated by signature, not by the human-selection row (step 9).** The owner's option named the existing
  human-selection ledger row. `record_human_selection` needs a `governance_decision` parent, and a blocked break has none. Its
  `selected_by` is a string the caller supplies, authenticated only as "written by the deployment". A reviewer signature checked
  against a roster sealed in the lens profile was built instead: the operator cannot produce it, and anyone holding the profile
  can check it. Cost: changing the roster means a new lens version, which starts a new pool.
- **The floor marker is an entry in `CONTRACT_CANONICAL_FIELDS`, not a new canonical form (step 10).** Phase 0 said "modelled on
  the attestation marker". That marker has its own field list and its own branch at each of the three recompute sites. Rule 3
  says never a second list, so the marker is one more line in the existing fixed-form list and is written through the existing
  shared path. It is not a contract row; the list's comment says so. `get_contract_rows` filters by counterparty and never
  returns it.
- **The floor marker is generic in name only (step 10).** `KNOWN_FLOORS` is `("lens",)`. Held gaps 3 (epistemic mode) and 4
  (evidence) each need their own check before their name is added. Neither was built.
- **Gap 5 pins, it does not remove (step 12).** The 26 skip sites and 5 production switches are all still there.

## Behaviour that changes on existing paths
- A governed decision judged through a `RegulatoryDeck` now has `live_lenses` in its hashed `output`. This includes the
  worker's CFPB path: its rows gain `{"regulatory:cfpb-ecoa-reg-b:1.0.0": null}`. Rows written before this change are untouched
  and verify as before. Without a deck the row and the `_write_decision` call are exactly what they were.
- `verify_chain` returns one more key, `unscreened`. `scripts/verify_ledger.py` prints those rows with a `?` prefix.
- `GovernedJudgment` has one more field, defaulted.
- Step 11: `bind_cassette_version` raises a binding conflict where it used to return `exists`, in one case: the version was
  first bound with a code hash and the later load presents none. Both in-repo callers always send one.
- Step 10: `verify_chain` can report an unscreened decision as a violation, only on a ledger where someone has recorded an
  `enforced` floor_policy row. No code path writes one.
- Step 13: `COMPLIANCE.md` is re-stamped at `main` @ `49697f4`. The pull request's CI had failed on the document freshness gate
  (`tools/doc_freshness.py`) from step 2 onward, and on nothing else; the suite, ruff and bandit passed there.

## Existing tests edited
No test that existed before this branch was edited. Two tests this branch added in steps 1 and 5 were edited by later steps,
under rule 6:
- Step 7: `Tests/test_binding_precedent.py::test_lens_is_silent_on_consistent_and_not_comparable_decisions`. One assertion: the
  not-comparable case now expects one finding. The name was left as it was.
- Step 9: `Tests/test_binding_precedent_first_light.py`. The profile declares its reviewer (block mode now requires one), and
  the step 4 review carries the reviewer's signature. Six lines replaced; the other first-light assertions are unchanged.

## Tests added
163, all passing.
- 69 in `Tests/test_binding_precedent.py` (no database)
- 5 in `Tests/test_decision_row_names_live_lenses.py`
- 15 in `Tests/test_lens_floor.py`
- 22 in `Tests/test_equal_footing.py` (no database)
- 18 in `Tests/test_binding_precedent_first_light.py`
- 20 in `Tests/test_floor_policy.py`
- 3 in `Tests/test_code_hash_floor.py`
- 4 in `Tests/test_repository_ratchets.py` (no database)
- 7 in `Tests/test_verify_precedent_tool.py`

Full suite at the end of step 13 (`python -m pytest . ../tools` from `sentinel_os/`): 1399 passed, 22 skipped, 0 failed. At the
end of step 6: 1341 passed. Before this branch: 1236 passed, 22 skipped. The 22 skips are the same ones, unrelated to this
work. `ruff==0.15.22 check .` and `bandit==1.9.4 -r . -c bandit.yaml` are clean. `tools/doc_freshness.py` prints FRESH.

## Not touched
No ledger column. No `OPTIONAL_HASHED_FIELDS` entry. No hard-coded key: the statement key is the caller's, reviewer keys are
public keys in the profile, and the tests generate every pair per run. No truncated hash. The lens is not in `regulatory_cassettes.LENSES` and `sentinel_worker.py` is
unchanged, so no worker inserts it and nothing is blocked outside the first-light test.

## Known limits
- The banded facts are the caller's claims. This proves the bar was applied evenly to the record, not that the record is true.
- Sentinel writes a decision row only for governed episodes, so only those enter the pool. A blocked break leaves a disclosure
  row and no decision row.
- The check in `judge` and the row write are not one transaction. Two concurrent decisions can each pass a check the other
  would have changed. `recheck_rows` is the authority and reports it afterwards.
- The index (step 8) is per process and in memory. A new boot rebuilds it from the whole record. Past `pool_limit` every
  decision is recorded as not comparable until the profile is replaced under a new version.
- A reviewer signature proves the holder of a declared key signed for this case. It does not prove the key is still held by
  that person, and there is no revocation short of a new lens version.
- The pool is scoped by lens identity only, across nodes and customers. Per-customer pools need the customer cassette lock.
- The statement is checked against rows; the rows must be verified separately (`verify_chain`, or the customer's copy through
  `twin_custody.verify_rows`). `tools/verify_precedent.py` (step 13) runs the replay and the lens floor on a copy, but the twin
  receiver itself does not: nothing runs them automatically as rows arrive.
- The lens floor is enforced only where a person has recorded it. `twin_custody.verify_rows` does not read floor_policy rows;
  the offline tool and `verify_chain` do. Enforcing the floor on a ledger with old unexplained gaps is safe, since only rows
  after the marker count, but a deployment that runs one node both with and without a deck will then fail verification.
- Nothing calls `record_floor_policy`. There is no command for it yet; it is a library call.
- The statement signer in first light is a key generated by the test. Who holds that key in production is undecided, and it
  must not be the operator alone.
- Lens floor: a lens version change counts as a removal of the old version and is owed a removal row. A deployment that runs
  two harnesses for one node, one with a deck and one without, will see every unscreened row reported.
