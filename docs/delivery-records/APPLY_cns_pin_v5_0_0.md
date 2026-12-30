# Delivery record: the CNS pin moves to v5.0.0

Branch: claude/circuit-validation-benchmark-8nelby

Source: the owner's instruction of 2026-12-30 to move every CNS pin to 5.0.0.

## Steps

1. Step 1: `sentinel_os/requirements.txt` moves from CNS `v4.5.1` (`37e336a`) to `v5.0.0` (`728eda6`). `README.md`,
   `docs/GLOSSARY_v1.md` and this record name the new pin. The `cns` package is the same at both tags but for its
   version string; the breaking changes of 5.0.0 are in `cns_composition`, from which this repository's code imports
   nothing. `contracts/digest-vectors.json` is byte for byte the same at both, so the vendored copy
   `sentinel_os/Tests/fixtures/cns_digest_vectors_v4.4.0.json` and its SHA-256 are unchanged.
2. Step 1a: commit `f7d14ba` makes the same pin move on `70a09a4`, the kernel GSA-815 vendors, and is merged here so
   that it is on `main`, as GSA-815's CI requires. GSA-815 can then move its CNS pin without taking newer kernel code.
   It adds nothing to this repository's files.

## Pre-existing tests edited

- `sentinel_os/Tests/test_cns_contract_compat.py`: the declared tag and commit, and the version, tag and commit of the
  sample install record. Only the pin text changed.
- `sentinel_os/Tests/test_cns_decision_contract.py`: one comment naming the pinned commit. No assertion changed.

## Not changed

- The CNS check of 2026-11-10 in `README.md` keeps its date and commit. It was not rerun.
- `sentinel_os/COMPLIANCE.md` and its stamp.
- No ledger column, key or hash rule.
