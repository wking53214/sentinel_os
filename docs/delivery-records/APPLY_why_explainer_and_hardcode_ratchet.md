# Delivery record: self-heal reasons and a governance-hardcode ratchet

Branch `feat/governance-hardcode-ratchet-and-why-explainer`. Two pieces recovered from Google Drive work that never reached the
repository. Both were buried in Graveyard `google-drive/2026-12-02-drive-only-work` on 2026-12-02 and judged to add something
`main` lacks.

## Steps
1. `governance/why_explainer.py`: `Explanation`, `WhyExplainer`, `RuleBasedExplainer`. A reason for one self-heal adjustment,
   built only from the drift signal and the healing band that the pipeline already computed. No model call. Source: the
   2026-07-09 `sentinel_os_fixes_v2.patch`. That patch's `ClaudeReasoningExplainer` was not ported, because a model's account of its own
   decision must not stand in the ledger as the system's reason.
2. `governance/self_heal_v1.py`: `heal()` writes the reason into each self-heal ledger entry under `"why"`, inside the chunk that
   `LogRotationManager` hashes into its chain. An edited reason therefore fails `verify()`. `HealRecord` gains an optional `why`
   field (last, default `None`). `heal()` takes an optional `explainer` (default `RuleBasedExplainer`). The applied values are
   unchanged.
3. `Tests/test_governance_hardcode_ratchet.py` and `Tests/fixtures/governance_hardcode_baseline.json`: a scan of the library (not
   `cassettes/`, not `Tests/`) for governance values written into code. It looks for:
   - literal fallbacks for cassette parameter keys;
   - literal healing bands;
   - literal trigger comparisons;
   - bare `DriftPolicy()`;
   - drift policy literals;
   - the IVR cassette's declared duration and long-wait values used as literals.

   Parameter names and values are read from the live schema. It is a ratchet: today's occurrences are recorded, a new one fails, and
   a fixed one fails until its row is deleted. Source: `test_no_governance_hardcodes_in_codebase` in the 2026-07-11 sentinel_item3
   patch.
4. This note.

## Finding for the owner
The ratchet records two occurrences, both in `load_test.py`: drift runs on `DriftPolicy()` library defaults (`metric_q` 90,
`rel_threshold` 0.40, `min_samples` 20). No cassette declares drift thresholds, so these governance values live in
`governance/drift_core_v1.py` rather than in a cassette. Moving them into the schema would be a separate change; this branch only
records the finding.

## Existing tests edited
None.

## Tests added
- 6 in `Tests/test_why_explainer.py`
- 5 in `Tests/test_self_heal_why.py`
- 3 in `Tests/test_governance_hardcode_ratchet.py`

## Not touched
No PostgreSQL ledger column, no `OPTIONAL_HASHED_FIELDS` entry, no keys. The self-heal reason lives only in the rotation ledger's
hashed chunk payload. Self-heal ledger entries written before this change have no `"why"` key, and `verify()` treats them exactly
as before.
