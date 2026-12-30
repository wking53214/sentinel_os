# Delivery record: a write after tampering no longer replaces the head anchor

Branch `claude/dazzling-cori-swy7rs`, from `main` @ `c69cd37` (sentinel_os #207). Date: December 30, 2026.

Owner decision (December 30, 2026): fix the anchor weakness found by the security review of the same date.

**Changed the same day by engine 1.2.0** (`APPLY_ledger_and_worker_hardening.md`, "Merge with the anchor fix"): the writer
now stops on a mismatch instead of warning and going on, and refuses a missing anchor when the ledger holds rows. The
text below describes the change as it was first merged.

## What was wrong

The head anchor is one signed file outside the database, holding the chain's last hash and its row count. Every append
rewrote it from whatever the table then held, without a look at the old one. So the anchor's protection lasted until the
next write. Shown on `c69cd37`: with rows removed from the end of the chain, `verify_chain` reported `TRUNCATED`; after
one ordinary append by the untouched writer it returned ok. The same held for a chain rebuilt with valid hashes. The
attacker needs write access to the database only, not the anchor file or the signing key.

Simultaneous writers also raced on the anchor. An older head could land over a newer one, and two threads of one process
could collide on the temporary file, in which case a row that was committed was reported as a failed append.

## What changed

Before it writes the anchor, the writer checks the one on disk: it must verify under a key held (current, previous or
retired) and the row at its sealed count must still carry its sealed hash. If not, the anchor stays as it is, a
`SECURITY WARNING` goes to stderr at every append, and `verify_chain` keeps reporting `TRUNCATED`. Reading the chain,
checking and writing now happen under the advisory lock the appends already use.

The append itself is not refused and does not raise. The row is already committed when the anchor is written, so an
error would tell the caller that a stored row had failed, and a retry would store it twice.

## Steps

| Step | What changed |
|---|---|
| 1 | `governance/ledger_postgres.py`: `_anchor_head` checks and writes under the lock; new `_anchor_conflict`. New `Tests/test_head_anchor_not_replaced.py` (9 tests). Seven fail on the old code; the other two pin that a chain that only grew, and a rotated key, are still anchored. |
| 2 | `DEPLOYMENT.md`, `TROUBLESHOOTING.md`, `README.md`, the operations runbook (section 12.2 step 2), `COMPLIANCE.md` (stamp and head anchor claim), changelog, records index, this record. |

## Pre-existing tests edited (rule 6)

None.

## Behaviour to know about

- An existing anchor that does not verify is no longer overwritten. After a key rotation that did not keep the old key in
  `ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS`, anchoring stops until the key is added back.
- A development database dropped while its anchor file stays now warns until the file is moved away.
- The fix does not look back. A ledger damaged before the upgrade and written to since has an anchor that fits the damage.

## Not changed

- Deleting the anchor file still lets the next append seal a new one. A first start looks the same.
- A compromised writer holds the signing key and the anchor path and can seal anything. The separate signer
  (`docs/architecture/OUTSTANDING_SEPARATE_SIGNER_v1.md`) is still not built.
- Nothing refuses to start or to write on a truncated ledger. The warning and `verify_chain` report it.
