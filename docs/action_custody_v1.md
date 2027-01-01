# Action custody: the handoff from an action gate, v1

[`observe-perceive`](https://github.com/wking53214/observe-perceive) decides whether an action may run, and runs it. This repo keeps the record. The two share a contract
and no code: neither imports the other, and this page is the contract. The sender is `custody_handoff.py` in that repo.

## What it gives

- **An outside copy.** The gate signs its own log, so whoever holds its key can rewrite it. Each receipt's digest is now in a ledger someone else can run.
  `tools/compare_action_log.py` names a log that was rewritten or shortened after the handoff.
- **A judgment that does not take the gate's word.** What the ruling allowed is held against an effect log kept by the system that was acted on.

## Setting it up

Run a worker with `SENTINEL_CASSETTE=governed_action`, on its own queue (`SENTINEL_QUEUE_ID`) and with its own ingress. A worker governs with one rule pack, so a worker
for mortgages cannot take these as well. Leave `SENTINEL_REGULATORY_LENS` unset: the rule pack names its own lens, `action_custody`, and the worker refuses to start without a lens that records every
case. (Otherwise a clean case would be acknowledged and kept nowhere, because the harness writes a row only for a case that goes to the governor.)

## What a case carries

Sent to `POST /submit-decision`, one per receipt, under an id built from the receipt's hash. Sending it twice stores it once.

| Field | An approved action | A refused one |
|---|---|---|
| `requested.effect` | `applied` | `none` |
| `requested.acted_on` | keyed digest of what was approved | absent |
| `requested.effect_count` | 1 | 0 |
| `requested.report_agrees` | true | true |

| Event | Stamp | Says |
|---|---|---|
| `decision_recorded` | attested | The gate's own account, and the receipt: its place in the log and its hashes |
| `effect_observed`, one per effect, 20 at most | verified | The effect happened |
| `effect_target_observed` | verified | What it acted on; the one that differs, if any does |
| `effect_log_checked` | estimated, with its method | How many effects there were, whether the account agrees, and that there was none when there was none |

Any difference between `requested` and what the events show needs a reason of three words or more in `outcome_reasons`, and sends the case to the governor. With no governor
configured the case is recorded as not approved, which is how a person finds it. The reason is in the `findings` of the `effect_log_checked` event; the decision row itself says only why the governor did not approve.

## What it does not show

- **That the effect log is independent.** The sender writes the stamps. If the gate can also write the effect log, a false claim arrives stamped as verified. Whoever deploys it has to keep them apart.
- **That a receipt was true when it was handed over,** or anything about one that never was. `compare_action_log.py` counts the receipts not in custody yet.
- **Anything about an effect with no slip and no matching refusal, or one logged after the case was sent.** The gate's own reconciler reports those.
- **Who the person was.** No text, name, reading or reason is sent. Artifact and effect digests are keyed by the sender, so they cannot be confirmed by guessing without its key. They still stand for an event, and rows here cannot be erased: take advice before sending cases about people.
