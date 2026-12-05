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
   writers racing for one position cannot both be recorded (until then they could; RT-12).
2. Since Step 19 the ledger records an entry only when the counterparty's whole chain, ending with it, passes
   `check_chain` under the signer and twin keys pinned in its own configuration (`ICEBERG_BAR_PINNED_KEYS`), with no
   default. Until then it checked no signature, and one entry with a garbage signature froze the signer for good
   (RT-13). Rotating a pinned key is not built: the signer's continuity check refuses a chain it did not sign.
3. The signer's state directory holds the openings (salts). Without them it cannot issue slips for past entries and
   refuses to sign again (its remembered head no longer matches). It must be backed up with the same care as the
   key. There is no recovery path yet.
4. Each commitment reads every decision row in one read (up to 1,000,000; the signer refuses beyond that), so its cost
   grows with the record.
5. An operator who withholds a slip, or a whole decision, from a person who never asks is not caught: only that person
   can tell, and only with a slip in hand.
6. The witness checks that coverage never fell without a valid notice and, since Step 15, that every commitment is
   upward closed (RT-3). It does not check that each commitment equals the bar the rows hold: a bar that is closed
   but lower or higher than the rows' is not caught by `tools/verify_bar.py`; an examiner with the full export and
   the lens profile can rerun `precedent_transparency.bar_bits`.
7. A lens version that changes the factor list, a cut point, a direction or an on-cut rule changes the grid. Until
   Step 9 only the factor list and sizes were signed, so moving a cut point under the same identity went unseen
   (RT-2). Steps 7 and 9 make the chain refuse any of these changes; moving a counterparty to a new grid needs a
   signed mapping between grids, which is not built.
8. Until Step 16 the roster for a notice was whatever the last commitment named, so an operator could install its own
   roster in one commitment (RT-4). Now the first commitment names the genesis roster and the roster changes only by
   a roster entry signed by a quorum of the roster it replaces. The genesis roster is still the signer's caller's
   word, and the reviewers are not checked against the lens profile's reviewers.
9. Without the person's receipt, a head the signer names falsely on a slip goes unseen by the person alone (asserted
   in `test_a_slip_must_use_the_commitments_the_decision_falls_between`). The receipt is the person's own decision
   row, which carries the head in its hashed output; with it, or with `tools/verify_bar.py --export`, the head is held
   to the row. How a person obtains and authenticates their row (`tools/verify_receipts.py` checks it) is outside
   this work, and the harness does not yet hand it to them.
10. The twin's countersignature defeats a split view only while the twin's key is outside the operator's hands. How
    the signer reaches the twin (the transport) is not built; the tests call it in process.
11. Each screened decision costs one backward read per named counterparty to find its bar head; no index was added,
    so the cost grows with the rows written since that counterparty's last bar entry.
12. The `last_row_id` each commitment publishes shows how many rows were written between commitments.

## Not independently checked

No verifier other than the author has tested Steps 1 to 8. The Phase 0 conditions still stand before any merge: a
third red-team round, no customer claims before a pilot, and an attorney's patent search.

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

