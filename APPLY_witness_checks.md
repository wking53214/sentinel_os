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

## Pre-existing tests edited (rule 6)

None. The new tests are in `Tests/test_witness_checks.py`; each one for steps 40 and 41 fails with its step's code
change undone.

## What it catches that the detector did not

A decision rewritten before it shipped: the primary and the replica then hold the same hashes, every hash and link
recomputes, and the detector used to say CLEAN. The replay recomputes each entry from the rows before it and reports
the rewrite (test `test_the_detector_catches_a_rewrite_made_before_the_rows_shipped`).

## Known limits

1. The checks need deep verification (a decryption key) and the whole chain from its first row. A replica that began
   mid-chain, or a run scoped to a narrower window, never runs them; the report says so and the verdict is not changed
   by it.
2. While a withheld row is still inside the shipping SLA it is PENDING, the chain is incomplete, and the checks do not
   run; the verdict is CLEAN until the SLA passes and the row is MISSING (FINDINGS).
3. A lens the chain never inserted fails nothing, so a lens file with a misspelt name, version or counterparty is
   silently never replayed (it is listed with `inserted: false`). A lens inserted under that identity with another
   content hash does fail.
4. The replay trusts what the writer sealed about each case (limit 1 of `APPLY_precedent_phase2_fixes.md`); the floors
   are reports until a named person enforces them.
5. Each run replays the whole chain; there is no incremental state, so the cost grows with the chain.
6. `twin_probe.py` does not take `--lens`; it runs the floors with deep verification but replays no lens.
7. The detector does not check Equal Footing Statements; `tools/verify_precedent.py --statement` does.

## Not independently checked

Steps 39 to 41 have only their author's tests until an independent retest reports.

## Gates

To be recorded after the full suite, ruff, bandit and the doc freshness gate are run on the final commit.
