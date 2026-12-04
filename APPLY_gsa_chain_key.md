# Delivery record: keyed GSA chain (history sweep DR-G6-017)

Branch: claude/history-sweep-round-3-xvbl9w

## Steps

1. Step 1 (commit 8da4def): `sage_k/gsa_adapter.py`. `compute_state_signature` takes an optional `key` (HMAC-SHA256
   when given, the old SHA-256 otherwise). `GsaUniversalAdapter` takes an optional `chain_key`: with it, inbound links
   are checked with the key in constant time and outbound links are signed with it; anchor re-entry and fork merge are
   refused with `GSA_UNVERIFIABLE`, because their expected hashes travel in the sender's headers. An empty key is
   refused. No default key exists anywhere.
2. Step 2: this delivery record.

## Pre-existing tests edited

None. New file `sage_k/Tests/test_gsa_chain_key.py` (5 tests). One of them asserts the limit that remains: an unkeyed
adapter still accepts a chain the sender forged.

## Not changed

- Unkeyed behaviour is unchanged, so existing callers and the demo keep working. A deployment that relies on the chain
  for trust must pass a key.
- Only the last link is verifiable: earlier history entries are hashes without their envelopes. With a key, the last
  link binds the entry before it, so a sender cannot substitute it without the key.
- Key provisioning and rotation are not part of this change; the key is a constructor argument.

## Verification

- `python -m pytest sage_k` (from sentinel_os/): 24 passed.
- `ruff==0.15.22 check .`: clean. `bandit -r . -c bandit.yaml`: exit 0, same as main.
- The full CI suite (needs Postgres, redis-server and root) was not run locally.
