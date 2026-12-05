# Delivery record: Precedent Transparency, Stage 1 (report mode)

Branch `claude/graveyard-repos-audit-0hqrcr`, from `main` @ `44e9e80`. Date: December 5, 2026.

The lender commits to its bar, cell by cell, before and after each decision, under a key the decision writer never
holds. A decided person can check their own case against that commitment with no database and no other person's
data. The customer's twin can check that the bar was never raised without a notice signed by the reviewers in force.
Nothing here blocks or delays a decision: report mode only.

## Owner decisions this work rests on

1. Who sees the bar (option b, December 5, 2026): each person sees only their own cell; only the commitment
   fingerprints (the chain entries, which carry roots, not bits) are public. The full openings go to the customer's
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

1. One signer per counterparty is assumed. `record_bar_entry` checks the next sequence number with a read before the
   append, outside the append's lock, so two signers racing on one counterparty could both write the same sequence
   number. That is detected, not prevented: the chain then fails `check_chain`, the signer refuses to continue and the
   witness reports it.
2. The ledger does not check the signer's signature when it records an entry; it checks the schema, the counterparty,
   the numbering and the digest. The signature is checked by the signer's own continuity check, by every slip check
   and by the witness, each under a key pinned by whoever checks.
3. The signer's state directory holds the openings (salts). Without them it cannot issue slips for past entries and
   refuses to sign again (its remembered head no longer matches). It must be backed up with the same care as the
   key. There is no recovery path yet.
4. Each commitment reads every decision row in one read (up to 1,000,000; the signer refuses beyond that), so its cost
   grows with the record.
5. An operator who withholds a slip, or a whole decision, from a person who never asks is not caught: only that person
   can tell, and only with a slip in hand.
6. The witness checks that coverage never fell without a valid notice. It does not check that each commitment equals
   the bar the rows hold; an examiner with the full export and the lens profile can rerun
   `precedent_transparency.bar_bits`, but `tools/verify_bar.py` does not.
7. A lens version that changes the factor list or the cut points changes the grid. Step 7 makes the chain refuse
   that; moving a counterparty to a new grid needs a signed mapping between grids, which is not built.
8. The roster for a notice is the one sealed in the last commitment, which the signer takes from its caller. The
   reviewers themselves are not checked against the lens profile's reviewers.

## Not independently checked

No verifier other than the author has tested Steps 1 to 8. The Phase 0 conditions still stand before any merge: a
third red-team round, no customer claims before a pilot, and an attorney's patent search.
