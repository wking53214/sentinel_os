# Delivery record: who a case comes from, and keys that can be cancelled

On `main` @ `d32b9e8`. Dates: January 1 and 2, 2027. Decisions 2, 7 and the first half of 9 in section 4 of
[`PRODUCTION_READINESS.md`](../assurance/PRODUCTION_READINESS.md). Findings (T and H) are in
[`ADVERSARIAL_FINDINGS.md`](../assurance/ADVERSARIAL_FINDINGS.md), section 7; results and scores in
[`EVIDENCE_TRUST_REPORT.md`](../assurance/EVIDENCE_TRUST_REPORT.md).

**What it changes.** The system a case comes from can sign it, and a person can require that. Then a worker that was taken over can
no longer invent or change a case without every checker naming it. A stolen signing key can be cancelled from a chosen row on. The
signer can run on another machine. An API key that submits cases cannot record a person's review.

**What it does not change.** A source can still lie. The source floor is off until a person turns it on. No column, no hash and no
older row changed. Nothing shows that a named person was there.

## Before you upgrade

The owner says no ledger runs outside tests. For one that does:

1. **Everyone who checks the ledger upgrades first**: the customer's detector, the auditor's tool, every job. An older checker does
   not see the new faults, and does not know a cut: it believes nothing a cancelled key signed.
2. **All workers at once.** After the first decision with event digests, a decision by an older worker is a violation for good.
3. Set `ICEBERG_REVIEWERS` at the web entrance. Without it, in production no key may review. A key that is listed cannot submit.
4. The customer's detector needs the keys or the registry now, to check signatures (`DEPLOYMENT.md`).
5. To have sources sign: "Who may say what a case is" in `DEPLOYMENT.md`. Register the source, see its cases arrive signed, and
   only then turn the floor on.

**Rollback.** Before the first decision of the new version: deploy the older build. After it, an older build writes rows that the
new checkers refuse, so go back only together with the checkers, and turn the source floor off first. A cancelled key stays so.

## Steps

| Step | Closes | What changed |
|---|---|---|
| 0 | | The baseline, before any change |
| 1 | T4, T5 | A decision seals what each of its events says, and every checker holds the event rows to it |
| 2 | T1, T2, T3, T6 | Source statements, and the floor that requires them (`governance/source_statement.py`, `scripts/evidence_source.py`) |
| 3 | T7, T12 | The customer's detector checks signatures. The auditor's tool holds the floors |
| 4 | T8, T11 | `scripts/signet_keys.py`, and a cut: a cancelled key counts up to a named row |
| 5 | T9 | `deploy/separate-signer/`, and a container check that attacks it |
| 6 | T11, T14 | Eight recovery drills in containers, in CI |
| 7 | T13 | `ICEBERG_REVIEWERS` |
| 8 | T15 | The format document, the guide, the threat model. Writing the document led a second checker to T15 |
| 9 | H1 to H9 | What a separate attacker found |
| 10 | H10 | What the author of the second checker asked |
| 11 | H11 to H15 | What the attacker found in step 9 |
| 12 | | These documents |

## Older tests changed

| Test | Step | Change |
|---|---|---|
| `test_event_coverage.py::_reported`, and `::test_the_audit_prints_an_unlisted_event` | 1 | An event no decision sealed was a remark and is a violation now |
| `test_floor_policy.py::test_the_marker_is_hashed_through_the_one_shared_list` | 2 | There is one more floor |
| `test_counted_rows.py::test_a_false_row_is_read_once` | 11 | The believed row is read again each time. The false ones are not |

## Evidence

See `EVIDENCE_TRUST_REPORT.md`, section 9, for commands and results, and section 13 for what is not proven. **No person outside
the project has reviewed this.**
