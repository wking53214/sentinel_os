# Delivery record: the CNS pin moves to v4.5.1

Branch: claude/circuit-validation-benchmark-8nelby

Source: the owner's instruction of 2026-12-23 to move every CNS pin to the current release.

## Steps

1. Step 1: `sentinel_os/requirements.txt` moves from CNS `v4.4.0` (`3c33217`) to `v4.5.1` (`37e336a`). `README.md`,
   `docs/GLOSSARY_v1.md` and this record name the new pin. The `cns` package is the same at both tags but for its
   version string. `contracts/digest-vectors.json` is byte for byte the same at both, so the vendored copy
   `sentinel_os/Tests/fixtures/cns_digest_vectors_v4.4.0.json` and its SHA-256 are unchanged.

## Pre-existing tests edited, all in step 1

- `sentinel_os/Tests/test_cns_contract_compat.py`: the declared tag and commit, and the version, tag and commit of the
  sample install record. Only the pin text changed.
- `sentinel_os/Tests/test_cns_decision_contract.py`: one comment naming the pinned commit. No assertion changed.

## Not changed

- The CNS check of 2026-11-10 in `README.md` keeps its date and commit. It was not rerun.
- `sentinel_os/COMPLIANCE.md` and its stamp.
- No ledger column, key or hash rule.
