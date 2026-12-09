# Delivery record: one decision per episode, enforced where the write happens

Branch `harden-episode-uniqueness`, from `main` @ `58c717d` (sentinel_os #176). Date: December 9, 2026.

Hardening item P0-1 from the December 9 rescore: concurrent duplicate decisions. The worker checked whether an episode
already had a decision (`episode_decision_exists`), then judged and wrote it as a separate step, with no unique index
behind the check. Two workers could both pass the check and both write. The same gap let two simultaneous corrections
name the same previous decision (a documented limit in `APPLY_outcomes_and_blocking.md`).

## Owner decisions

- The worker that loses the race leaves a note on the chain (owner's choice B, December 9, 2026): closing it with no
  note would leave the audit trail short of what happened.
- What to do about duplicates already on an existing ledger is the owner's call. Nothing here changes or removes them.

## Steps

| Step | What changed |
|---|---|
| 1 | `append_decision` checks, under the advisory lock it already takes for the write, that the episode has no original decision yet (or, for a correction, that no decision already replaces the one named). A refusal chains a `decision_attempt_blocked` note in the same transaction and returns a falsy `DecisionBlocked` instead of raising, so the circuit breaker does not count a race as a ledger failure. `GovernanceHarness._write_decision` raises `DecisionBlockedError` after the breaker call. The worker runs a refused job through its normal path once more, so the loser is judged against the winner: a duplicate (acked), an `episode_conflict` (dead-lettered, as if the two had arrived in sequence) or a correction recorded after the winner. A second refusal in a row returns the retryable write-failed shape. |
| 2 | Two partial unique indexes as the database backstop: `idx_unique_original_decision` (one original per episode id) and `idx_unique_replaced_decision` (each decision replaced at most once). Created at boot when missing; a ledger that already holds such duplicates boots without them and warns on stderr. New read-only `find_episode_duplicates()` lists them. The `episode_decision_exists` docstring no longer says there is no backstop. |
| 3 | `COMPLIANCE.md` note and this record. |

## The note on the chain

A base row, the canonical form `append()` already writes (`action_type`, `node`, `previous_value`, `applied_value`,
`reason`, `data`, `previous_hash`), so `verify_chain` and the twin's `recompute_current_hash` cover it with no new
code. `action_type` is `decision_attempt_blocked`; the hashed `data` names the episode, why it was refused
(`duplicate_original` or `already_replaced`), the decision already on the chain, and the refused attempt's output.
No column was added (rule 3).

The note is written in the same transaction as the refusal rather than as a separate later step: the refusal and its
note stand or fall together, so a refusal can never commit without its note.

## Pre-existing tests edited (rule 6)

None. The new tests are in `sentinel_os/Tests/test_episode_uniqueness_race.py`. Each race test holds two workers at
the end of their pre-check until both have passed it, then lets both write. The four step 1 tests fail on the code at
`58c717d` (both workers wrote; a racing change was recorded instead of refused as a conflict; two corrections replaced
the same decision; the stale pre-check let a second decision through).

## Verification

Full suite (`pytest . ../tools`) on a local native Postgres 16 and Redis, provisioned the way CI does: 2,091 passed,
22 skipped, 0 failed after step 2. `ruff==0.15.22 check .` clean, `bandit -r . -c bandit.yaml` no issues,
`tools/doc_freshness.py` passes after step 3.

## Known limits

1. A worker that loses the race has already consulted the governor before its write is refused, so that call's cost is
   spent. The rerun does not call the governor again unless the loser turns out to be a correction of the winner.
2. A plain redelivery that the pre-check catches (a crash between commit and ack) is acked as before and leaves no
   note. Notes record refusals made under the lock, which only a real race produces.
3. The conservation boundary runs before the write, so a refused attempt has passed it. It writes no row of its own.
4. Existing duplicates on a deployed ledger, if any, keep the backstop indexes from being created there until the
   owner rules on them. The lock check protects new writes either way.
