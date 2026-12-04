# Delivery record: GSA chain key from the environment (history sweep DR-G6-017 follow-up)

Branch: claude/history-sweep-round-3-xvbl9w

## Steps

1. Step 1 (commit c464274): `sage_k/gsa_adapter.py`. When no `chain_key` is passed, `GsaUniversalAdapter` reads
   `GSA_CHAIN_KEY` (UTF-8 bytes). With `FORTRESS_ENV=production` and neither set, or `GSA_CHAIN_KEY` empty, the
   constructor raises `RuntimeError`. A passed key wins over the environment. There is no default key. Outside
   production an unset key keeps the unkeyed chain, so existing callers and the demos behave as before.
2. Step 2: `DEPLOYMENT.md` and `.env.example` document `GSA_CHAIN_KEY`; this delivery record.

## Pre-existing tests edited

None. Five new cases in `sage_k/Tests/test_gsa_chain_key.py`.

## Not changed

- The production switch is the existing `FORTRESS_ENV=production`, the same one the audit key uses.
- The check runs when the adapter is built, not at import, so importing `gsa_adapter` in production without a key
  still succeeds; building an adapter does not.
- A machine that sets `GSA_CHAIN_KEY` turns every adapter built without a key into a keyed one, which refuses anchor
  re-entry and fork merge with `GSA_UNVERIFIABLE` (see `APPLY_gsa_chain_key.md`). Senders and receivers must share
  the key.
- Key rotation is not part of this change.

## Verification

- `python -m pytest sage_k` (from sentinel_os/): 29 passed.
- `ruff==0.15.22 check .`: clean. `bandit -r . -c bandit.yaml`: exit 0.
- The full CI suite (needs Postgres, redis-server and root) was not run locally.
