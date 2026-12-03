# PARKED: do not merge

This branch is an experiment sandbox, not a candidate for main. Do not open a pull request from it into main.

## What it is

Uncommitted sentinel_os edits from 2026-11-06, recovered on 2026-12-03 and committed on the commit they were made against (`3db93f0`):

- `sentinel_os/canonical_fields.py`: `validate_uai2_provider_record` and `uai2_provider_execution_canonical`, a fixed canonical form for a new `uai2_provider_execution` ledger row. The UAI-2 record rides in `input_data`; no new column.
- `sentinel_os/governance/ledger_postgres.py`: `record_uai2_provider_execution`, plus verify-chain support.
- `sentinel_os/twin_custody.py`: the twin's matching support.
- `sentinel_os/Tests/test_uai2_provider_ledger.py`: 62 tests (they need a throwaway Postgres).

## Why it is parked

It ledgers `uai2.provenance.v1`, the record format of UAI-2's retired provenance layer. Nothing produces that format today, so the row would be unused on main. It merges cleanly with main, but its value depends on whether the provenance design comes back in UAI-2.

## Related

- UAI-2 branch `parked/uai2-provenance`: the layer that produces these records. Also parked.
