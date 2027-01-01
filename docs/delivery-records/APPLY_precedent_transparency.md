# Delivery record: Precedent Transparency, Stage 1 (report mode)

Branch `claude/graveyard-repos-audit-0hqrcr`, from `main` @ `44e9e80`. Date: December 5, 2026.

The lender commits to its bar, cell by cell, before and after each decision, under a key the decision writer never
holds. A decided person can check their own case against that commitment with no database and no other person's
data. The customer's twin can check that the bar was never raised without a notice signed by the reviewers in force.
Nothing here blocks or delays a decision: report mode only.

## Owner decisions this work rests on

1. Who sees the bar (option b, December 5, 2026): each person sees only their own cell; only the chain entries are
   public. Each carries its map's root, never the bits, plus the grid, the roster in force and the id of the last
   decision row it was sealed from. (Until Step 14 a commitment also carried how many approvals set the bar, which
   with one's own slip could reveal other cells; red-team round 3, RT-10.) The full openings go to the customer's
   twin or an examiner, never to a decided person.
2. Who runs the signer (option a, December 5, 2026): a separate signing service run by the lender's compliance
   function, with the customer's twin as its monitor. The worker that writes decisions never holds the signer's key.

## Steps

| Step | What changed |
|---|---|
| 1 | `bar_proofs.py`: the checker a person runs. Salted Merkle map over the lens's band grid (one bit per cell, fixed positions), the signed chain per counterparty, quorum notices, and the slip verdict (CLEAN, or BREAK, OMITTED, BAR_RAISED_WITHOUT_NOTICE, VOID). Standard library plus `cryptography` only; a test holds it to that and runs it isolated with an empty environment. |
| 2 | `precedent_transparency.py`: the bar read from decision rows through the Binding Precedent lens's own index (favourable frontier plus baseline), and the witness's raise check over every opening. |
| 3 | Two hashed record kinds, `bar_commitment` and `bar_notice` (`canonical_fields.py`), and `record_bar_entry` / `bar_chain` on the ledger (`governance/ledger_postgres.py`). The ledger refuses an entry that is not the next one of its counterparty's chain or whose digest is not honest. |
| 4 | `bar_signer.py`: the signer service. Key from a file or the environment with no default; owner-only state; refuses to sign past a chain it cannot vouch for; notices need a quorum of the roster in force; slips and the witness bundle. |
| 5 | `tools/verify_bar.py`: the offline witness check, with the signer's key pinned by the caller. Optionally matches the chain to a ledger export's bar rows and checks one slip. |
| 6 | `Tests/test_precedent_transparency_first_light.py`: the Stage 0 scenario on the real harness, deck, mortgage cassette and lens (report mode), three runs. |
| 7 | `bar_proofs.check_chain` refuses a chain whose grid changes (`GRID_CHANGED`). |
| 8 | This record, and the `COMPLIANCE.md` note and stamp. |
| 9 to 24 | Red-team round 3 fixes; see the dated section below. |

## Pre-existing tests edited (rule 6)

None. All new tests are in files this run created: `Tests/test_bar_proofs.py`, `test_precedent_transparency.py`,
`test_bar_ledger_rows.py`, `test_bar_signer.py`, `test_verify_bar_tool.py` and
`test_precedent_transparency_first_light.py` (Step 7 added one test each to the first and the fourth). No new skip
site: the PostgreSQL-backed tests take availability from the existing ledger fixture.

## Gates

After each step: the new tests, every test that imports the changed modules, the repository ratchets and `../tools`
(691 passed after Step 7), `ruff check . ../tools` clean, and `bandit -r . -c bandit.yaml` exit 0.

Full suite (`pytest . ../tools`, as CI runs it) after Step 6: 1790 passed, 11 failed, 18 errors, 22 skipped. None of
the 29 is in a file this run touched, and the same 29 fail the same way on an untouched copy of `main` @ `44e9e80`.
The 11 failures need Redis on `localhost:6379`; with Redis started, all 11 pass on this branch. The 18 errors are
`test_twin_live.py`, which needs `/usr/local/bin/twin_ensure_services` from the CI image and was not run here. The
22 skips are existing skip sites. `tools/doc_freshness.py` is FRESH with this record's commit.

## How the new rows are hashed (rule 3), for the owner's review

Rule 3 allows new hashed data only in the `output` mapping or in `OPTIONAL_HASHED_FIELDS`, "never a second list".
The bar entries are not fields of a decision row; they are rows of two new record kinds. Each is hashed through the
existing per-kind fixed-form table `CONTRACT_CANONICAL_FIELDS` in `canonical_fields.py`, which the writer
(`_append_contract_row`), `verify_chain` and `twin_custody.recompute_current_hash` already share: two entries were
added to that one table, `("bar_counterparty", "seq", "entry")` for each kind. No new column, no unhashed data (the
whole entry is inside the hashed `data`), and no second list. This reading of rule 3 is ours; if the owner reads the
rule as forbidding new entries in that table too, the alternative is a new hashed slot, which rule 3 forbids, so the
question would need an owner decision either way.

The field is named `bar_counterparty`, not `counterparty`, because `get_contract_rows` selects on
`data->>'counterparty'`; a bar row never reads as a contract row (tested).

`governance/ledger_postgres.py` and `canonical_fields.py` are not among the governance code modules whose hash the
cassette labels carry, so no cassette version label changed (`test_cassette_version_labels` passes).

## What the first light showed (Step 6)

| Criterion | Result |
|---|---|
| Every honest slip is CLEAN | 480 of 480 in each of the three runs |
| A denial above the bar is BREAK, seen by that person alone | Yes, in each run |
| An unrecorded approval is OMITTED, seen by that person alone | Yes; the equal case denied afterwards sees nothing, as expected |
| A version change with a tighter bar and no notice is reported | The person: BAR_RAISED_WITHOUT_NOTICE. The witness: INCONSISTENT, listing the raised cells, including the person's. Later honest denials in raised cells are flagged too, correctly |
| A notice signed by the roster clears the change and nothing else | Cleared; BREAK and OMITTED still reported; the witness is CONSISTENT |
| A notice signed outside the roster | The signer refuses to record it; forced onto the chain anyway, it clears nothing |
| A commitment with an edited bar | VOID (BAD_SIGNATURE) |
| The ledger | `verify_chain` ok in each run; every row, bar rows included, recomputes for the twin; the witness bundle is exactly the export's bar rows |
| The checker needs no database | Runs with `-I`, an empty environment and no connection |

## Known limits

1. One signer per counterparty is assumed. Since Step 18 the next-entry check runs under the append lock, so two
   writers racing for one position cannot both be recorded (until then they could; RT-12). Since Step 49 the write check reads only the chain's tail (the last commitment and what
   follows it), under the same lock; `verify_chain` and `tools/verify_bar.py` are what audit the stored history.
2. Since Step 19 the ledger records an entry only when the counterparty's whole chain, ending with it, passes
   `check_chain` under the signer and twin keys pinned in its own configuration (`ICEBERG_BAR_PINNED_KEYS`), with no
   default. Until then it checked no signature, and one entry with a garbage signature froze the signer for good
   (RT-13). Rotating a pinned key is not built: the signer's continuity check refuses a chain it did not sign.
3. The signer's state directory holds the openings (salts). Without them it cannot issue slips for past entries and
   refuses to sign again (its remembered head no longer matches). It must be backed up with the same care as the
   key. There is no recovery path yet.
4. Each commitment reads every decision row in one read (up to 1,000,000; the signer refuses beyond that), and since
   Step 36 so does the twin's recomputation of it, so its cost grows with the record. With a commitment after every
   approval (owner decision 3(a), Step 38) the first light's 500 decisions take about 7 minutes per file run.
5. An operator who withholds a slip, or a whole decision, from a person who never asks is not caught: only that person
   can tell, and only with a slip in hand.
6. The witness checks that coverage never fell without a valid notice and, since Step 15, that every commitment is
   upward closed (RT-3). Since Step 36 (owner decision 1(a), R4-3) the twin recomputes every commitment before it
   countersigns: from its own replica of the decision rows and the lens profile, the bits must be
   `precedent_transparency.bar_bits` over the rows, and `last_row_id` must be current (at least every decision row
   the replica holds). This holds only while the replica and the profile are the twin's own: a twin reading the
   operator's database (as the tests do) checks nothing the operator cannot also change. `tools/verify_bar.py` alone
   still does not recompute the bar; an examiner with the full export and the profile can rerun `bar_bits`.
7. A lens version that changes the factor list, a cut point, a direction or an on-cut rule changes the grid. Until
   Step 9 only the factor list and sizes were signed, so moving a cut point under the same identity went unseen
   (RT-2). Steps 7 and 9 make the chain refuse any of these changes; moving a counterparty to a new grid needs a
   signed mapping between grids, which is not built.
8. Until Step 16 the roster for a notice was whatever the last commitment named, so an operator could install its own
   roster in one commitment (RT-4). Now the first commitment names the genesis roster and the roster changes only by
   a roster entry signed by a quorum of the roster it replaces. Since Step 35 (owner decision 2(a), R4-6) the
   genesis roster is pinned outside the operator's hands: in the twin's configuration, in the ledger's
   (`ICEBERG_BAR_PINNED_KEYS` carries `roster`) and in every checker's pins (`tools/verify_bar.py --roster`), and a
   quorum is a majority of the roster, never fewer than two. Who writes those configurations is a deployment matter,
   and the reviewers are not checked against the lens profile's reviewers.
9. Without the person's receipt, a head the signer names falsely on a slip goes unseen by the person alone (asserted
   in `test_a_slip_must_use_the_commitments_the_decision_falls_between`). The receipt is the person's own decision
   row, which carries the head in its hashed output; with it, or with `tools/verify_bar.py --export`, the head is held
   to the row. Since Step 32 (R4-10) `tools/verify_bar.py --export` refuses a receipt row whose hash does not
   recompute, and since Step 44 (R5-5) it reads no receipt or bar head from an export that is not one hash chain
   from genesis (every link, every row hash). Whether that chain is the ledger's own, to its head, needs the head
   anchor: `tools/verify_receipts.py`; since Step 50 (R6-5) `tools/verify_bar.py --export` needs `--anchor` and
   `--trusted-fingerprints` and holds the export to that same anchored check. Since Step 62 the library function
   `verify_bar.check`, called with an export and no anchor, can no longer return CONSISTENT: it answers INCONSISTENT
   with a "not anchored" reason when nothing else failed. `check_slip` takes the receipt as given: a person must first check their row
   against the anchored chain. How a person obtains their row is outside this work, and the harness does not
   yet hand it to them.
10. The twin's countersignature defeats a split view only while the twin's key is outside the operator's hands. How
    the signer reaches the twin (the transport) is not built; the tests call it in process.
11. Each screened decision costs one backward read per named counterparty to find its bar head; no index was added,
    so the cost grows with the rows written since that counterparty's last bar entry.
12. The `last_row_id` each commitment publishes shows how many rows were written between commitments.
13. `BAR_NOT_CURRENT` (Step 37, owner decision 3(a), R4-4) is a flag, never a block. The ledger counts any binding
    approval under a lens of the counterparty after its last commitment, including one the bar already covered, and
    an honest refusal stamped between an approval and the commitment the signer makes right after it is flagged too.
    The finding says the bar a refusal was judged against was not current, not that the refusal broke precedent; it
    needs the receipt. Since Step 40 it also counts an approval in the last commitment's window made under a lens
    other than the one that commitment sealed, and since Step 41 a consistent approval whatever its recorded binding.
14. The twin refuses a commitment while its replica lags the signer, or has moved past it (a decision landed between
    the signer's read and the countersignature). The signer drops the entry; nothing commits again on its own.
15. A person's own bits across commitments, with upward closure and each commitment's `last_row_id`, can tell them
    something about another decision (a cell covered right after a single approval). Not fixed (R4-11).
16. Reviewers can open a notice's retracted root before signing (`BarSigner.notice_opening`,
    `bar_proofs.retracted_cells`, Step 33, R4-15), but nothing makes them: a reviewer who signs the terms unopened
    signs what the root says, not what the reason says.
17. An approval the lens recorded as not binding (an acknowledged exception) never joins the bar and reads no OMITTED
    (Step 31, R4-7). Whether an exception was justified is the reviewers' matter and is not checked here. Since
    Step 41 (R5-2) the bar reads binding from the entry's status as the rule does, not from the recorded flag; an
    entry whose status itself was faked is caught only by the full replay (`binding_precedent.recheck_rows`, run by
    the twin's `witness_checks` and `tools/verify_precedent.py`), not by the bar. Since Step 59 (R7-4) the bar is not
    read from a row whose bands are not whole numbers from 0 to the number of cuts: the signer and the twin refuse
    to seal or countersign, so a faked entry cannot cover no cell or every cell. A faked status or outcome is still
    caught only by the full replay.
18. The chain may still change lens without a notice: that stays a recorded raise, which the witness reports (first
    light tests 4 and 6). Since Step 40 (R5-1) a refusal judged against a bar of another lens than the one that
    decided it reads `LENS_NOT_IN_FORCE`; since Step 46 (R6-1) the twin, the ledger and every checker pin the watched lens. A commitment under another lens is
    refused, and only a valid notice from the lens in force moves the watch. A raise a chain shows without a notice is
    still reported as a raise.
19. A lens change races with approvals. A notice's signed terms fix its place in the chain, so committing an
    approval made while reviewers sign moves that place and voids their signatures; not committing it leaves it
    outside every commitment under its lens, so it later reads OMITTED (and refusals meanwhile are flagged). The
    honest operator prepares the notice with no approvals in flight. Not built: a notice that names a row range.
20. The twin holds one lens profile for every lens identity of its counterparty. A new version that keeps the grid
    but changes, say, the baseline bar or the outcome fields is refused when the honest signer commits under it
    until the twin is given that version's profile. Not built: a profile per identity in the twin.
21. (Round 6, R6-3; owner chose option (a) on December 9, 2026, Step 61.) A decision evaluated under the lens in force before a notice moved the
    watch, and stamped after the notice, reads `LENS_NOT_IN_FORCE` (or `BAR_NOT_CURRENT`). The ledger stamps after
    evaluation, and the decision row does not record when it was evaluated, so no slip rule can tell an honest decision
    in flight across the change from one made under the wrong lens. Not built. Options: (a) keep this a documented limit,
    with the operating rule that no decision is in flight between `prepare_notice` and `record_notice`; (b) record in each
    decision's hashed output the chain position it was evaluated at, and judge it against the lens in force there (a
    change to every new decision row, and to the harness that writes them). Report mode rules out blocking decisions while
    a notice is pending. The owner chose (a). The operating rule, which the lender must keep: no decision is in flight
    between `prepare_notice` and `record_notice`, that is, none is evaluated before the notice is recorded and stamped
    after it. A decision that does cross a notice reads `LENS_NOT_IN_FORCE` for its person; that is a false alarm, not a
    hidden break, and the lender answers it from its own log of the decision's evaluation time. Revisit (b), recording
    the evaluation position in each decision's hashed output, before a pilot if operations cannot keep decisions quiet
    across a notice.

## Not independently checked

No verifier other than the author has tested Steps 1 to 8. The Phase 0 conditions still stand before any merge: a
third red-team round, no customer claims before a pilot, and an attorney's patent search. Rounds 3 and 4 were run;
round 4 found 15 issues, fixed in Steps 25 to 39 below; round 5 found 5 more, fixed in Steps 40 to 44, and a sixth
round runs before any pull request.

## Red-team round 3 fixes (December 5, 2026)

A fresh reviewer that had not written the code was given it, the claimed guarantees and the threat model, and
reported 14 findings (RT-1 to RT-14); the full report and its attack tests are kept privately, outside this
repository. Each fix below is one step and one commit, with tests. Two needed the owner's choice:

- Owner decision 1(a): a slip is tied to the moment of decision. The ledger stamps the bar head (the counterparty's
  last chain entry) into each screened decision's hashed output under its append lock; the slip must use the
  commitments that head and the row id fix; the person's own row is their receipt. And the customer's twin
  countersigns every chain entry; a person and the witness accept only countersigned entries.
- Owner decision 2(a): a roster change is its own chain entry, signed by a quorum of the roster it replaces; any other
  change of roster is a finding.

| Step | Finding | What changed |
|---|---|---|
| 9 | RT-2 | The signed grid carries cut points, directions and on-cut rules; a slip's own copy is never read. |
| 10 | RT-7 | The person pins the counterparty with the keys; a slip or chain for another counterparty is VOID. |
| 11 | RT-5 | A notice's signed terms include its place in the chain, so a signed notice cannot be replayed. |
| 12 | RT-6 | A quorum counts distinct keys; a roster that lists one key twice counts for nothing. |
| 13 | RT-11 | Malformed input is VOID (person) or INCONSISTENT (witness), never a crash. |
| 14 | RT-10 | A commitment no longer publishes how many approvals set the bar. |
| 15 | RT-3 | A committed bar must be upward closed; the signer refuses one that is not, the witness reports it. |
| 16 | RT-4, decision 2(a) | Genesis roster on the first commitment; changes only by a quorum-signed `bar_roster/1` entry. |
| 17 | RT-8, decision 1(a) | `bar_witness.py`: the twin countersigns every entry; `NOT_WITNESSED` otherwise. |
| 18 | RT-12 | The next-entry check runs under the ledger's append lock. |
| 19 | RT-13 | The ledger checks the whole chain under keys pinned in `ICEBERG_BAR_PINNED_KEYS`; no default. |
| 20 | RT-1, decision 1(a) | Decision rows carry `bar_heads`; slips must use the positions they fix; receipts. |
| 21 | RT-9 | The signer signs every slip; an unsigned or edited slip is VOID. |
| 22 | RT-14 | Counterparty names cannot name another directory; state directory and files owner-only, never through a link; a key file others can read is refused. |
| 23 | | First light checks receipts and roster changes on the real path. |
| 24 | | Documentation corrected to the code (this section, the limits above, owner decision 1's wording, module docstrings, the `COMPLIANCE.md` stamp sentence). |

A decision row's hashed `output` gains one ledger-written entry, `bar_heads`, under rule 3's existing hashed slot; a
caller-supplied `bar_heads` is refused, as `gate` already is. The new `bar_roster` record kind is hashed through the
same shared fixed-form table as the other two. No column was added.

### Pre-existing tests edited (rule 6), by step

All are in files this work created. No assertion was weakened; each edit supplies what the step now requires.

- Step 9: `test_a_wrong_opening_or_a_different_grid_is_void` (the case uses bands outside the signed grid, since the
  slip's cut points are no longer read); `test_grid_follows_the_profile_in_sorted_factor_order` (the grid's new keys).
- Step 10: every `check_chain`, `check_slip` and `verify_bar.check` call passes pins instead of a key; the two
  isolated-run tests write a pins file.
- Step 16: the `test_bar_proofs.py` chain helper's `commit` takes a roster.
- Step 17: the signer tests' helper and `from_env` calls gain a twin; the chain helper and re-sign sites add the
  twin's signature; the witness-tool re-sign tests sign as the twin too and the command-line test passes
  `--witness-pub`; first light builds a twin.
- Step 19: fixtures and helpers in `test_bar_ledger_rows.py`, `test_bar_signer.py`, `test_verify_bar_tool.py` and the
  first light pin keys; the ledger-rows entry helper builds a whole grid, a roster and the twin's signature.
- Step 20: test lens identities take the lens's three-part form; the chain helper gives commitments `last_row_id`
  and slips a head and row id; first light builds its unrecorded-approval slip with the head and row the ledger
  would have stamped; `test_an_honest_bundle_is_consistent_with_its_ledger` expects the new ledger line.
- Step 21: the chain helper signs its slips; `test_the_cut_points_are_signed_so_moving_one_is_a_grid_change` and the
  Step 20 receipt test re-sign the slip they edit.
- Step 22: `test_key_comes_from_a_file_and_the_name_is_its_fingerprint` makes its key file owner-only.

### Gates

After each of Steps 9 to 23: the six bar test files (130 passed after Step 22) and every test that imports a changed
module (586 passed), with PostgreSQL and Redis up and any skip counted as a failure; `ruff check . ../tools` clean;
`bandit -r . -c bandit.yaml` exit 0. `tools/doc_freshness.py` is FRESH with this record's commit.

Full suite (`pytest . ../tools`, as CI runs it, with PostgreSQL and Redis up) after Step 24: 1869 passed, 0 failed,
18 errors, 22 skipped. The 18 errors are `test_twin_live.py`, which needs `/usr/local/bin/twin_ensure_services` from
the CI image, as after Step 6. The 22 skips are the existing skip sites, the same count as after Step 6; the six bar
test files run with no skip.


## Red-team round 4 fixes (December 6, 2026)

A fresh reviewer, given the code after Step 24 and the same threat model (the operator holds the signer key and
state and may call any signer or ledger method; it never holds the twin's key), reported 15 findings, R4-1 to
R4-15: 4 High, 5 Medium, 6 Low. The report and its 38 attack tests are kept privately, outside this repository.
The owner chose, on December 6, 2026: 1(a) the twin recomputes the bar from its own replica before it
countersigns; 2(a) the genesis roster is pinned outside the lender's control; 3(a) the signer must commit after
any approval that changes the bar before the next decision is stamped, which, because report mode never blocks or
delays, is built as a ledger flag and a finding (`BAR_NOT_CURRENT`); 4(a) one step per fix, then a fifth round.

| Step | Finding | What changed |
|---|---|---|
| 25 | R4-14 | A Merkle path must have the depth the grid's size gives, so a cell has one place in the tree. |
| 26 | R4-2 | Every commitment names a whole `last_row_id` no earlier than the one before (`BAD_ROW_ID`). |
| 27 | R4-8, R4-9 | An entry JSONB would not store exactly is refused before anyone signs (`BAD_VALUE`); the signer drops a pending entry the twin refused. |
| 28 | R4-13 | A grid has at most 65,536 cells. |
| 29 | R4-12 | The witness tool and the person's command line answer, never crash, on unreadable input. |
| 30 | R4-1 | A slip names its lens; with a receipt, its cell and outcome must be the ones the row sealed. |
| 31 | R4-7 | An acknowledged exception approval (not binding) reads no OMITTED; the slip's `binding` is held to the receipt. |
| 32 | R4-10 | `tools/verify_bar.py --export` refuses a receipt row whose hash does not recompute. |
| 33 | R4-15 | Reviewers can open a notice's retracted root before signing. |
| 34 | R4-5 | A valid notice up to the head lowers the bar a refusal is judged against; a notice before the bar after excuses OMITTED; a lens the bar moved off commits no more; a notice first seals the decisions made since the last commitment. |
| 35 | R4-6, decision 2(a) | The genesis roster is pinned (twin, ledger, checkers); a quorum is a majority. |
| 36 | R4-3, decision 1(a) | The twin recomputes every commitment from its replica and requires `last_row_id` to be current. |
| 37 | R4-4, decision 3(a) | The ledger stamps `bar_not_current` into a decision's hashed output; a refusal so flagged reads `BAR_NOT_CURRENT` with the receipt. |
| 38 | | First light's honest operator commits after every approval; no receipt is flagged. |
| 39 | | Documentation (this section, the limits above, the `COMPLIANCE.md` stamp sentence). |

A decision row's hashed `output` gains a second ledger-written entry, `bar_not_current`, in the same existing hashed
slot as `bar_heads` (rule 3); a caller-supplied one is refused. No column and no record kind was added.

### Pre-existing tests edited (rule 6), by step

All are in files this work created. No assertion was weakened; each edit supplies what the step now requires.

- Step 26: `test_bar_ledger_rows.py`'s `_entry` helper gives commitments `last_row_id`;
  `test_the_operator_cannot_install_its_own_roster` gives its hand-built commitment one.
- Step 30: the signer's `_slip` takes the lens identity, so the two forged slips in `test_bar_signer.py` and the
  first light's unrecorded-approval slip pass it; the `test_bar_proofs.py` chain helper's slips and the Step 25
  test's slips name a lens of acme.
- Step 31: both `test_bar_proofs.py` slip builders add `"binding": True`.
- Step 34: `test_bar_signer.py`'s `_decide` takes an optional lens identity (default unchanged).
- Step 35: pins and twins carry the genesis roster: `PINS` and two twin calls in `test_bar_proofs.py`; `_twin`, `_pin`
  and the bad-name test in `test_bar_signer.py`; `PINNED` in `test_bar_ledger_rows.py`; the first light's twin and
  pinned keys; in `test_verify_bar_tool.py`, two hand-made pins and `--roster` on the two command-line tests.
- Step 36: the twin takes a replica and an opening: `_twin` and `_signer` pass the ledger and profile; the bad-name
  and no-roster twin calls pass a replica; the two-entries-at-one-position test seals its second entry with a valid
  opening; the path-depth test countersigns its hand-built entries with `_witness`; the grid-limit test passes an
  empty replica; the first light's twin reads its own ledger connection.
- Step 37: first light `test_10`: the receipt verdict is the slip-only verdict plus `BAR_NOT_CURRENT` exactly when
  the refusal's receipt is flagged, and the command-line check expects the same.

### Gates

After each of Steps 25 to 38: the six bar test files (166 passed after Step 38), and after Steps 35 and 37, which
changed `governance/ledger_postgres.py`, every test that imports a changed module (586 passed), with PostgreSQL and
Redis up and any skip counted as a failure; `ruff check . ../tools` clean; `bandit -r . -c bandit.yaml` exit 0.
`tools/doc_freshness.py` is FRESH with this record's commit.

## Red-team round 5 fixes (December 6, 2026)

A fresh reviewer, given the code after Step 39, the same threat model and rounds 3 and 4's findings, reported 5 new
findings (R5-1 High, R5-2 to R5-5 Low) and reran round 4's attacks: 12 of 15 no longer work, and the 3 that do
(R4-10, R4-11, R4-15) are limits 9, 15 and 16. The report and its attack tests are kept privately, outside this
repository. The owner chose to fix all five, one step each, then run a sixth round before any pull request.

| Step | Finding | What changed |
|---|---|---|
| 40 | R5-1 | `bar_proofs.lens_in_force`; a refusal judged under another lens than the bar in force reads `LENS_NOT_IN_FORCE`; the ledger's `bar_not_current` stamp counts an approval in the last commitment's window under another lens. |
| 41 | R5-2 | The bar reads binding from the entry's status as the rule does (`precedent_transparency.implied_binding`); the stamp counts a consistent approval whatever its recorded binding. |
| 42 | R5-3 | Deep nesting is VOID or INCONSISTENT: `unstorable` walks with its own stack, `verify_bar` guards `check_chain`, both command lines catch RecursionError. |
| 43 | R5-4 | The closure check walks single stronger steps (cells x factors), not every pair. |
| 44 | R5-5 | `tools/verify_bar.py --export` reads no receipt or bar head from an export that is not one hash chain from genesis. |
| 45 | | Documentation (this section, limits 9, 13 and 17, new limits 18 to 20, the `COMPLIANCE.md` stamp). |

No column, record kind or hashed field was added in round 5.

### Pre-existing tests edited (rule 6), by step

- Step 40: `test_bar_proofs.py`'s chain helper and hand-built entries use real lens identities of acme (`LENS`,
  `LENS2`) in place of `"lens:1.0"` and `"lens:2.0"`, and its slips name the lens in force at their head.
- Step 44: `test_an_honest_bundle_is_consistent_with_its_ledger` expects the new ledger line.

### Gates

After each of Steps 40 to 44: the bar test files (all six after Steps 40, 41 and 44) and, after Steps 40 and 41,
which changed `governance/ledger_postgres.py`, every test that imports a changed module (586 passed), with PostgreSQL
and Redis up and any skip counted as a failure; `ruff check . ../tools` clean; `bandit -r . -c bandit.yaml` exit 0.
`tools/doc_freshness.py` is FRESH with this record's commit.

## Red-team round 6 fixes (December 7, 2026)

A sixth reviewer, given the code after Step 45, reported 7 findings (R6-1 High, R6-2 to R6-7 Low). The owner chose
option (a): fix all seven as numbered steps, then run a seventh round before any pull request. The findings and their
attack tests are kept privately, outside this repository.

| Step | Finding | What changed |
|---|---|---|
| 46 | R6-1 | The watched lens is pinned. The twin, the ledger's pinned keys (`ICEBERG_BAR_PINNED_KEYS`, a `lens` entry) and each person's pins name it. `bar_proofs.lens_step` and `lens_now` move it only by a valid notice from the lens in force. `check_chain` refuses any commitment under another lens (`LENS_NOT_IN_FORCE`, `BAD_LENS`, `NOTICE_NOT_FROM_LENS_IN_FORCE`). The signer refuses to commit under any lens but the one in force. `tools/verify_bar.py` takes `--lens`. |
| 47 | R6-1, R6-2 | The not-current flag counts only approvals under the lens in force, recorded after the last commitment's `last_row_id`; the window of the commitment before it is gone. An approval under another lens neither sets the flag nor hides it. |
| 48 | R6-4 | The bar-moving reasons are signed in the grid, when the profile has some (`grid_of` adds `bar_moving_reasons`; a profile without them keeps its old grid). The not-current flag counts an approval when the bar does (`implied_binding`: status and reason, not the recorded binding), using the reasons in the last commitment's grid. Migration: a chain committed before this step under a profile with bar-moving reasons has a different grid and is refused as `GRID_CHANGED`; such a chain must be genesised again. |
| 49 | lock | The ledger's bar write check reads the chain's tail only: the last commitment, the roster in force at it and the entries after it, folded by `bar_proofs.check_entry`, the per-entry step `check_chain` now also folds. No whole-chain check runs under the append lock. The write check still refuses what the whole-chain check refuses; a stored chain that fails is not re-verified on write, so `verify_chain` and `tools/verify_bar.py` remain the audit of stored history. |
| 50 | R6-5 | `tools/verify_bar.py` holds an export to the ledger's own head: with `--anchor` and `--trusted-fingerprints` (and `--key-file` or the environment key) it runs the same check as `tools/verify_receipts.py`. `--export` without them is refused on the command line (exit 2). Without an anchor the output says the export is not shown to be the ledger's own. A rewritten export re-hashed row by row passes the keyless walk and fails the anchor. |
| 51 | R6-6 | A malformed export (not an object, a row with no usable id, no rows list) is a verdict on both command lines, never a traceback: `tools/verify_bar.py` prints `INCONSISTENT   ledger: the export cannot be read (...)`, `tools/verify_receipts.py` prints `TAMPERED row=- ...`. `load_export` raises `ValueError` instead of `SystemExit`. A key file that cannot be read is a finding in `verify_bar`. |
| 52 | R6-7 | A malformed replica row (a lens entry without its bands, or a row without an id) is a refusal, never a crash: the twin refuses to countersign with `... cannot be read from my replica's rows (...)`; the signer refuses to commit with `... the bar cannot be read from the ledger's rows (...)`. No row is skipped, so a twin that cannot read its rows does not sign for them. |

Status after Step 52: R6-1 closed (Steps 46 and 47); R6-2 closed by construction (Step 47: one watched lens, so an
approval under another lens neither flags nor hides); R6-4 closed (Step 48); the lock finding closed (Step 49); R6-5,
R6-6 and R6-7 closed (Steps 50 to 52); R6-5 is closed on the command line and stays open for a library caller who gives no anchor (limit 9). R6-3 was left open for the owner's decision, and on December 9, 2026 the owner chose (a), a documented limit with an operating rule (limit 21, Step 61). Limits 1, 9 and 18 were
updated for Steps 46, 49 and 50. Deployment: the pinned keys (`ICEBERG_BAR_PINNED_KEYS`) carry a `lens` entry per
counterparty, and `tools/verify_bar.py` takes `--lens`, and with `--export` also `--anchor` and `--trusted-fingerprints`.
A chain committed before Step 48 under a profile with bar-moving reasons has another grid and must be genesised again.

### Pre-existing tests edited (rule 6), by step

- Step 47: none.
- Step 48: none. The grid change is present only when a profile has bar-moving reasons, so the exact grid assertion in
  `test_precedent_transparency.py` is unchanged.
- Step 49: none.
- Step 50, `test_verify_bar_tool.py`: (a) `test_the_tool_runs_as_a_command_and_exits_zero_only_when_consistent` gains
  the three anchor arguments on its command line; its assertions are unchanged. (b)
  `test_an_honest_bundle_is_consistent_with_its_ledger` lists one more `ledger` line, the new "not anchored" line for an
  export checked without an anchor. (c) The `sealed` fixture gains the anchor, key file, fingerprint and keys fields
  (additive; no existing field changes).
- Step 51: none. Step 52: none.
- Step 46, fixture plumbing for the pinned lens: `test_bar_proofs.py` (`PINS` and the twin constructor take `LENS`);
  `test_bar_signer.py` (`_pin` and `_twin` pin the lens; two twin constructors take `IDENTITY`);
  `test_bar_ledger_rows.py` (the pinned lens per counterparty; the lens of its entries; the race test's rivals differ
  by `map_root` instead of by lens, since a rival under another lens is now refused on its lens alone);
  `test_verify_bar_tool.py` (`--lens` on each command line, and the pins of each `check` call);
  `test_precedent_transparency_first_light.py` (the twin takes the first lens; the pins name it).
- Step 46, chains that committed under a second lens with no valid notice to move the watch there (the R6-1
  condition; the assertions are unchanged): `test_bar_proofs.py`: `test_coverage_lost_without_a_notice_is_a_raised_bar`,
  `test_a_notice_without_a_roster_quorum_does_not_clear_the_raise`, `test_a_signed_notice_is_good_for_one_place_in_the_chain_only`,
  `test_the_roster_changes_only_by_a_quorum_of_the_roster_it_replaces` (the lens follows the notice), and
  `test_the_counterparty_is_pinned_by_the_person_never_read_from_the_chain` (zenith's own lens).
- Step 46, new behaviour asserted (the signer refuses what it once sealed): `test_bar_signer.py`:
  `test_without_a_notice_the_witness_sees_the_raise` (the second-lens commit is refused; no raise is sealed) and
  `test_a_commitment_under_a_decoy_lens_clears_nothing` (the decoy is refused; the refusal the bar covers is a BREAK).
  `test_verify_bar_tool.py`: `test_a_raised_bar_without_notice_is_found` (the dropped notice fails the lens rule before
  any raise is read).
- Step 46, `test_precedent_transparency_first_light.py`: the first-light run commits through two helpers. A commitment
  under the lens in force is recorded; a commitment under another lens is refused and the refusal kept. Decisions are
  judged by the bar in force. `test_4` is renamed `test_4_a_raised_bar_with_no_notice_is_refused_at_the_signer` and
  asserts the refusal, a wrong-lens finding and a break for the person, and a CONSISTENT witness (nothing raised was
  sealed); `test_6` asserts the same for a forced notice that moves nothing; `test_11` commits the watched bar after
  the roster change.

22. (Round 7, R7-3.) The twin takes an exclusive file lock (`chain.lock` in its private directory) around each
    countersignature, so two callers on one state directory cannot both sign a position. Two twin processes on
    different state directories are two twins, each with its own chain. Since Step 63 the signer holds its own file
    lock (`signer.lock` in its state directory) around read, seal and record. The lock covers one state directory on
    one machine: two signers on different directories or hosts are not held back by it, and the twin is what refuses
    the later entry.

## Red-team round 7 fixes (December 9, 2026)

A seventh reviewer, given the code after Step 54, reported 5 findings (R7-1 to R7-3 Medium, R7-4 and R7-5 Low). All
five reproduced against a copy of that code. They are fixed as Steps 55 to 59. The R6-3 decision was the owner's, and
it was made on December 9, 2026 (option (a), limit 21, Step 61). The findings and their attack tests are kept privately, outside this repository.

| Step | Finding | What changed |
|---|---|---|
| 55 | R7-5 | An entry's `seq` must be an `int`. `check_entry` compared with `!=`, so `1.0` and `True` passed the chain, the twin and the ledger, and then no slip could be issued for decisions stamped at that head. Now `BROKEN_CHAIN`. |
| 56 | R7-1 | A reviewer key has one canonical base64 spelling. One Ed25519 key has four, so one reviewer listed twice passed `roster_problem`, and one signature under two names counted as a quorum. `roster_problem` now refuses a key that is not in canonical form (`canonical_key`) and counts duplicates on the decoded bytes. |
| 57 | R7-2 | Every commitment names the roster in force. A commitment with no roster was legal, so a reader that starts at a commitment (the ledger's not-current flag) judged a quorum notice against an empty roster and missed the lens change. Now `BAD_ROSTER`. |
| 58 | R7-3 | The twin holds an exclusive per-counterparty file lock around read, check and save, so two entries at one position cannot both be countersigned (limit 22). |
| 59 | R7-4 | The bar is not read from a row whose bands the rule could not have written (`bar_bits` raises, so the signer and the twin refuse). Limit 17 updated. |

Status after Step 59: all five round 7 findings closed. Deployment: a roster key written in a non-canonical base64
form (not produced by `generate_keypair`) is now refused and must be re-entered in its canonical form; a chain whose
commitment omits its roster, or whose entry carries a non-integer `seq`, was never produced by the signer and is now
refused.

### Pre-existing tests edited (rule 6), by step

- Step 55: none. Step 56: none. Step 58: none. Step 59: none.
- Step 57, `test_bar_tail_check.py`: `test_a_commitment_that_names_no_roster_takes_the_roster_in_force` is renamed
  `test_a_commitment_that_names_no_roster_is_refused` and asserts the refusal (the ledger raises and the chain is
  unchanged) where it asserted that the entry was recorded. Its fixture, its entry and its first line are unchanged;
  the module docstring line that described the old behaviour is updated, and `pytest` is imported for the check.

## Owner decision on R6-3 (December 9, 2026), Step 61

The owner chose option (a): keep the in-flight decision across a lens change a documented limit (limit 21), with the
operating rule that no decision is in flight between `prepare_notice` and `record_notice`. No behaviour changed. This
step edits the delivery record, `COMPLIANCE.md` and one docstring (`BarSigner.prepare_notice`). No pre-existing test
was edited. Option (b) stays available before a pilot.
