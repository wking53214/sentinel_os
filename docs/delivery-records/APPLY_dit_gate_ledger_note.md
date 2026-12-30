# The DIT gate's docstring matches what the ledger seals (2026-12-30)

One numbered step. Documentation only; no behaviour changes.

1. `sentinel_os/epistemic/dit_gate.py`: the module docstring said the DIT
   verdict is never added to the ledger. That was true when the gate landed.
   `governance_harness._write_decision` now seals a summary of it in the hashed
   `output` mapping as `output.reasoning_integrity`. The docstring says so.

Pre-existing tests edited: none.

Tested: `test_epistemic_dit_gate.py`, `test_integrity_summary.py`,
`test_governance_harness_integrity_record.py` and `test_strictness_floor.py`,
plus ruff and bandit. The full suite was left to CI.
