# Delivery record: the customer's witness runs the replay and the floors

Branch `claude/new-session-k4aims`, from `main` @ `a1ee521` (sentinel_os #164). Date: December 4, 2026.

Owner-approved item 8: the witness runs the checks itself, built after Phase 2. Before this, the replay and the lens
floor ran only when someone ran `tools/verify_precedent.py` on an export, and neither the customer's witness nor that
tool read the evidence or strictness floor (known limit 18 of `APPLY_precedent_phase2_fixes.md`).

## Where the checks run, and why there

The receiver (`twin_receiver.py`) stores sealed envelopes and holds no key that opens them, so it cannot run a check
over row content as rows arrive without being given the customer's key, which would undo the reason it is blind. The
customer's detector (`twin_detector.py`) already opens and recomputes every row under the customer's own key (custody A)
or the custodian's decrypt API (custody D) when deep verification is on. The checks run there, on every detection run,
with no separate step.

## Steps

| Step | What changed |
|---|---|
| 39 | `witness_checks.py`: the lens, evidence and strictness floors over opened rows (reported until a `floor_policy` row on the chain enforces that floor, as `verify_chain` reads them), and per lens in hand its sealed content hash and the Binding Precedent replay. A lens the rows never inserted is listed and fails nothing. A row naming no `record_kind` that carries a `decision_output` fails. `sealed_lens` moved here from the offline tool. The helper steps 40 and 41 depend on, committed first. |
| 40 | `tools/verify_precedent.py` takes `sealed_lens` and its floors from `witness_checks`, and also reports the evidence and strictness floors; an enforced finding on either is INCONSISTENT. Its result gains `floors`; `floor` is still the lens floor. |
| 41 | `twin_detector.py`, with deep verification, runs `witness_checks` over the rows it opened when they are the whole chain from its first row; `--lens` (repeatable) names the lenses to replay. An enforced floor finding, a replay mismatch or a lens inserted with another content hash makes the verdict FINDINGS. The report gains `witness_checks` (None without deep verification; `ran: false` and why when the rows are not the whole chain). |
| 42 | Runbook section 12.5, `COMPLIANCE.md` note, this record. |
| 43 | The detector requires an opened row to be the row its slot names (its id, `current_hash` and `previous_hash` are the slot's); any other is DIVERGE (`plaintext_not_the_slot_row`). Retest 4, D1, D2, D3. |
| 44 | `witness_checks` fails a row naming no `record_kind` whatever it carries, a row with no integer id, and a lens whose entries the rows carry without its insertion; a floor or replay that cannot be read is a failure, not a crash (the offline tool's floors are guarded the same way). Retest 4, D3, D5, D6, D7. |
| 45 | The detector walks the opened rows with `twin_custody.verify_rows` (no keys) before trusting them, so a row hidden from the replica and the feed alike, or an unsigned floor release after an `attestation_policy` marker, is a finding. The checks do not run while a row is awaited inside the SLA. Retest 4, D4, D8. |
| 46 | Docstrings and this record corrected to what the retest showed; `COMPLIANCE.md` note extended. |

## Pre-existing tests edited (rule 6)

None. The new tests are in `Tests/test_witness_checks.py`; the tests for each of steps 40, 41, 43, 44 and 45 fail
with that step's code change undone.

## What it catches that the detector did not

A decision rewritten before it shipped: the primary and the replica then hold the same hashes, every hash and link
recomputes, and the detector used to say CLEAN. The replay recomputes each entry from the rows before it and reports
the rewrite (test `test_the_detector_catches_a_rewrite_made_before_the_rows_shipped`). As first built (steps 39 to
41) the operator could still get a CLEAN verdict over such a rewrite in four ways the retest found: sealing a row
whose own hashes differ from the slot's (D1, D2), leaving out a row in the replica and the feed alike (D4), or leaving
out the lens's insertion row (D5). Steps 43 to 45 close each one.

## Known limits

1. The checks need deep verification (a decryption key), every replica entry opened, and a first row that starts the
   chain. A replica that began mid-chain, or a run scoped to a window that leaves entries unopened, never runs them;
   the report says why and that alone does not change the verdict. (An entry left unopened because it diverged is
   already FINDINGS.)
2. While a withheld row is still inside the shipping SLA it is PENDING and the checks do not run; the verdict is CLEAN
   until the SLA passes and the row is MISSING (FINDINGS).
3. A lens the rows neither insert nor carry entries for fails nothing, so a lens file with a misspelt name, version or
   counterparty is silently never replayed (it is listed with `inserted: false`). A lens inserted under that identity
   with another content hash, or whose entries the rows carry without its insertion, does fail.
4. The replay trusts what the writer sealed about each case (limit 1 of `APPLY_precedent_phase2_fixes.md`); the floors
   are reports until a named person enforces them.
5. Each run replays the whole chain; there is no incremental state, so the cost grows with the chain.
6. `twin_probe.py` does not take `--lens`; it runs the floors with deep verification but replays no lens.
7. The detector does not check Equal Footing Statements; `tools/verify_precedent.py --statement` does.
8. The chain walk runs with no keys: it checks links, hashes, and that an accountable row after an
   `attestation_policy` marker carries a signature, but not that the signature is valid. Signatures are checked only
   by a caller that holds the attestation keys (`verify_chain` on the primary, or `verify_rows` with keys).
9. Without deep verification the detector still compares only consecutive ids for linkage, so a row left out of the
   replica and the feed alike is caught only by the customer's submission record (true before this work).

## Not independently checked

Steps 39 to 42 were retested by a verifier that did not write them (27 attack tests): it found 8 defects, D1 to D8
(three high: D1, D2 and D5 each gave a CLEAN verdict over a rewritten decision), and seven inaccurate doc claims, all
corrected in step 46. Steps 43 to 45 fix the defects. After them its file passes 25 of 27 as written; the other two
assert that the checks do not run on a chain with a row left out, which step 45 changed so that they run and fail.
With that one assertion removed from each, all 27 pass and both verdicts are FINDINGS. Steps 43 to 46 have no other
independent check. The retester's file is not committed; its attacks are carried by the new regression tests.

## Corrections made during the run

The first full-suite run (after step 42) had 15 failures, all in `test_twin_live.py`, all "service never became
healthy" for the twin receiver. That file passed in full when run alone before and after it, and the independent
retest was running tests at the same time; the failures were not reproduced. The full suite is rerun on the final
commit (Gates).

## Gates

Run on step 46 (`0ad6808`), with nothing else running: full suite 1618 passed, 22 skipped (the baseline: research
mode off and no Census key), 0 failed, including all of `test_twin_live.py`; ruff exit 0; bandit exit 0; doc freshness
gate exit 0 (FRESH).
