# Delivery record: checkpoint freshness takes the earlier of the keeper's and the custodian's times

Branch `harden-checkpoint-freshness`, from `main` @ `ebe3006` (sentinel_os #195). Date: December 12, 2026.

Owner decision (December 12, 2026, option A): fix the freshness weakness found while checking the static review of the
checkpoint work (#187), before an outside reviewer runs it.

## What was wrong

`check_checkpoints` with `max_age_seconds` (the probe's `--checkpoint-max-age`) judged a copy fresh by `recorded_at`,
the time its keeper (the customer's twin or Sentinel's ledger) says it recorded the copy, and took the newest across all
keepers. Shown on `ebe3006` with a scratch run:

- One keeper recording an old checkpoint again, 9,000 seconds after the custodian signed it, made the probe call a
  custodian with a one-hour limit fresh.
- A `recorded_at` of infinity or not-a-number made the probe call it fresh at any age. The ledger's timestamp column can
  hold infinity.

Either needs a keeper to record a copy late or with an impossible time. The finding exists to catch a custodian that
stops handing out checkpoints; one keeper's clock alone should not be able to silence it.

## What changed

A copy now counts as fresh at the earlier of `recorded_at` and the checkpoint's signed `issued_at`, and only when both
are finite numbers. The spec previously said freshness follows the keeper's clock and not the custodian's; that
sentence is replaced. The tradeoff: a custodian whose clock runs behind makes its own copies look older, which can only
raise the finding early, never hide it.

`newest_recorded_at` keeps its name in the report and now holds that earlier time.

## Steps

| Step | What changed |
|---|---|
| 1 | `twin_custodian.py`: new `_vouched_time`, used by `check_checkpoints`; docstring. New `Tests/test_custodian_checkpoint_freshness.py` (5 tests): an old checkpoint recorded again is stale, infinity and not-a-number do not turn the check off, a custodian clock running ahead does not look fresh, a checkpoint recorded when issued is fresh, a live checkpoint is fresh. Three fail on the old code. |
| 2 | Spec section 7.4 finding row and report field note, `COMPLIANCE.md` dated note, this record. |

## Pre-existing tests edited (rule 6)

None.

## Not changed

A custodian that pre-signs checkpoints with future `issued_at` values, together with a keeper that records them late,
can still look fresh. That is two parties acting together, which the checkpoint design already leaves out of scope.
