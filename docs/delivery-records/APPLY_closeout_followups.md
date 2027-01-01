# Follow-ups: two Precedent Transparency limits and a mortgage scoring fix (Steps 62 to 64)

The owner asked for these on January 1, 2027. All three were already recorded as open: the two limits in
`APPLY_precedent_transparency.md` (9 and 22), and the scoring defect from the private first-light notes.

| Step | What changed |
|---|---|
| 62 | `verify_bar.check`, given an export and no head anchor, no longer returns CONSISTENT. The command line already refused this case. |
| 63 | `BarSigner` holds a file lock (`signer.lock`) around read, seal and record, across threads and processes on one state directory. |
| 64 | The mortgage cassette rounds its score to two decimals before the tier cutoffs. |

## Step 64 changes decisions

One mismatch plus one thin reason scored 0.6000000000000001 and was tiered "good". Two mismatches scored 0.6 and were
tiered "poor". Both now score 0.6 and are tiered "poor", which is what the written cutoff (good above 0.60) says. No
other combination of this cassette's penalties changes tier. The label moves to `mortgage:mortgage-v1:1.0.6`; a
ledger bound to an earlier label keeps that binding, and rows already written are unchanged.

## Deployment

- A caller of `verify_bar.check` that passes an export must now pass `anchor` and `keys` to get CONSISTENT.
- The signer's state directory gains one file, `signer.lock`.
- The lock is per state directory on one machine. It does not coordinate signers on different hosts.

## Pre-existing tests edited (rule 6), by step

- Step 62, `test_verify_bar_tool.py`: `test_an_honest_bundle_is_consistent_with_its_ledger` passes the anchor and
  keys. Its assertions are unchanged.
- Step 62, `test_precedent_transparency_first_light.py`: the shared setup passes the anchor and keys to its one
  `verify_bar.check` call. No assertion changed.
- Step 62, `test_verify_bar_anchor.py`: two assertions added to the unanchored-export test.
- Step 63: none (one test added).
- Step 64, `test_mortgage_cassette.py` and `test_governance_harness.py`: the expected label is 1.0.6.
  `test_cassette_version_labels.py`: the recorded mortgage label and code hash, as that file's instructions require.
