# Delivery record: move reinforcement learning out of the kernel (DR-G4-020)

Branch `claude/history-sweep-round-3-xvbl9w`, steps 5 to 8, based on `main` @ `fd3607e`. This is PR 2 of the plan `PLAN_rl_out_of_ivr_core.md` (Claude_History/history_sweep/plans), Option A, sentinel_os part only. The kernel is meant to be domain-blind; `rl` (a cassette's `compute_reward`) was declared in the kernel and in two kernel cassettes, and called nowhere in sentinel_os or GSA-815. The contract now belongs to GSA-815, which registers it with the kernel's validator as its own opt-in capability (`GSA-815/rl_capability.py`, the same pattern as `telephony_capability.py`).

## Order with GSA-815
GSA-815 vendors this repo as a submodule pinned to a commit (`vendor/sentinel_os` @ `28bb32c` at the time of writing), so nothing here reaches GSA-815 until its pin moves. Before the pin moves past step 7, GSA-815's IVR cassette must import `CAPABILITY_RL` and `ReinforcementLearning` from its own `rl_capability.py` (plan PR 1, being done separately). After the pin moves, GSA-815's IVR cassette needs a version label neither repo has used (2.0.7 in the plan, step 8 of PR 3), because the shared code hash moved.

## Steps
5. `cassettes/ivr_cassette.py`: removed the rl import, base class, manifest entry and `compute_reward`; docstring updated. Version `standard-ivr` 2.0.3 -> 2.0.6. 2.0.4 and 2.0.5 are skipped on purpose: GSA-815's own IVR cassette uses those labels under the same name, and a label reused for different code makes a bound ledger refuse it.
6. `cassettes/banking_cassette.py`: the same removal; docstring updated. Version `banking-v1` 2.0.4 -> 2.0.5.
7. `cassette_capabilities.py`: removed `CAPABILITY_RL`, `ReinforcementLearning`, its registry entry and its docstring line. A manifest naming `rl` is now an unknown capability on the kernel alone.
8. `cassettes/README.md` and this note.

Steps 5 and 6 come before step 7 because both cassettes imported the constant step 7 removes.

## Tests added (each fails on the code before its step)
- `Tests/test_rl_out_of_kernel.py`: IVR manifest, snapshot and version label (step 5); banking manifest, snapshot and version label (step 6); the registry has no `rl`, and a cassette that declares `rl` is refused until an application registers the capability, then validates (step 7).

## Existing tests edited (rule 6)
- `Tests/test_cassette_snapshot_forensics.py` (step 5): the asserted IVR snapshot capability list drops `"rl"`. Nothing else in the test changed.
- `Tests/test_capability_gate.py` (step 6): `test_cassette_that_enables_what_is_asked_passes` asked banking for routing, rl and self-healing and now asks for routing and self-healing; its docstring and the now-unused `CAPABILITY_RL` import follow. Run unedited against the step 6 cassette, that test fails.
- `Tests/test_gsa815_contract.py` (step 7): `CAPABILITY_RL` and `ReinforcementLearning` removed from the `cassette_capabilities` symbol list. The file's header asks for this when GSA-815 stops importing a symbol from the kernel, which its companion change does.

## Choices recorded
- `mortgage_cassette.py` is not bumped (stays 1.0.1), although step 7 moves its code hash. The version comments in the IVR and banking cassettes call for a bump when the shared surface moves, but the kernel cassettes were not bumped for the last three moves of that surface (`6dfe8c9` cassette_capabilities, `3d82d93` regulatory_deck, `18a6072` regulatory_cassette_interface), so `mortgage-v1:1.0.1` already names more than one code hash on `main`. A bump here alone would not restore the rule. A ledger that bound `mortgage-v1:1.0.1` refuses a later bind with a different code hash (`bind_cassette_version`), so this is worth its own item: decide whether the kernel cassettes are bumped on every shared-surface move.
- Ledger rows written before this change keep `"rl"` in their cassette snapshots and keep their hashes. Nothing re-validates an old snapshot's capability names against the registry.

## Left alone on purpose
- The comments naming RL engines in `array_ops.py`, `governance/ledger_postgres.py` and `governance/human_selection_v1.py`, as the telephony removal did. The plan lists them as leave-alone.
- `cassette_interface.py` docstrings that mention "reward signals" in a list of domain-shaped surfaces; editing them moves the shared code hash again for prose only.
- `docs/architecture/*` inventory tables that list banking with "RL" at 2.0.3; they were already stale (banking was 2.0.4) and are not maintained per change.
- `Tests/fixtures/ledger_export_pre_receipts.json` still lists `"rl"`: it is a pre-change export and must keep its bytes.

## Verification
See `APPLY_history_sweep_round_3.md` for the per-step and full-suite test runs, ruff, bandit and doc_freshness on this branch.
