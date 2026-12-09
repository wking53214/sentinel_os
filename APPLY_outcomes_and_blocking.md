# Outcome results, proof of obligations, blocking prerequisites and linked corrections

Owner decisions of December 9, 2026, after #173 merged. Every value about a live customer stays a placeholder: there is
no customer yet. Builds on `APPLY_precedent_watch_only.md` (steps 47 to 73), whose known limits these steps address.

## Steps

| Step | What changed |
|---|---|
| 74 | `loan_results.py`: closes loan outcome obligations on the twin from a servicing results CSV. Only an open obligation with a resolution the cassette classifies is written, with an explicit provenance; every other row is reported with why; a re-run writes nothing new. |
| 75 | The operations runbook's "Loan results and the outcome schedule" (the importer and an ordered schedule for sync, derive, supersession, import and sweep), `COMPLIANCE.md`'s sweep entry, this record. |

## Pre-existing tests edited (rule 6)

None so far.

## Known limits

1. `loan_results.py` posts unsigned transitions, the same posture as `obligation_supersession.py`; the transition
   endpoint accepts an optional customer signature that neither sends.
2. Nothing in this repository schedules the importer or the sweep; the runbook's schedule is a recommendation.
