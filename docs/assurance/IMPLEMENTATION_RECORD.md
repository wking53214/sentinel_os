# Implementation record, January 1, 2027

Of the trust review. What the evidence-trust campaign changed is in
[`APPLY_evidence_trust.md`](../delivery-records/APPLY_evidence_trust.md).

What was changed, against which attack, and how it is shown. The numbers are those of `ADVERSARIAL_FINDINGS.md`. Upgrade,
rollback and edited tests are in
[`APPLY_trust_review.md`](../delivery-records/APPLY_trust_review.md).

Rule followed: find the seam, show the fault, make the smallest change that stops it, show that the attack fails, break the
change on purpose and see a test notice.

## Steps

| Step | Finding | The correction | Shown by |
|---|---|---|---|
| 0 | | Baseline, before any change | |
| 1 | P1, P3, P4, P9, P10, P11, P13 | A factor is compared with figures of its own kind. A denial whose request named no outcome is screened. An AI answer that cannot be stored is a failed review. More personal field names refused | `test_stated_figures.py`, `test_case_facts_review.py` |
| 2 | P2, P5, P6, X1 | No letter for a decision a person went against. Reasons stand on a line of their own. The approver sees outcome, governor and findings | `test_letter_release.py` |
| 3 | Priv-P1 | A start waiting behind a held lock gives up and says so | `test_runtime_only_writer.py` |
| 4 | S5, S6, S9, X3 to X7, X9 | One time limit for each outside call (`deadline.py`). SIGNET is back when it answers. An older registry is refused by a running process. The review routes use the configured ledger. Only `True` passes | `test_signet_connection.py`, `test_governance_decider.py`, and the file of each part |
| 5 | EV-1, 2, 3, 5 to 8, S1 to S4, S8, X2, X6 | See below | `test_counted_rows.py`, `test_signet_connection.py` |
| 6 | EV-6, and a copied binding | The two places where the attack scripts still got through step 5 | `test_counted_rows.py` |
| 7 | X10, P8 | Guides corrected | Read against the code |
| 8 | | Drafts of these documents | |
| 9 | B5, B9, B10 | Odd bodies read the same by every checker. Lists fetch in larger pages | `test_counted_rows.py` |
| 10 | B1 to B9, B15, C1, C2 | One judge for each ledger, which asks where a key and a marker begin each time. The writer refuses a replaced key. Two indexes. A job is held, not spent, while SIGNET is busy. Numbers hashed as the database returns them | `test_counted_rows.py`, `test_signet_connection.py`, `test_verify_receipts_malformed.py` |
| 11 | C3, C4 | `ledger_format_v1.md`, and the guides that claimed too much | `test_ledger_format.py` |
| 12 | C, a word | Both verifiers give a fault the same name | `test_counted_rows.py` |
| 13 | A1 to A4, and the cause of B10 | A body of any shape is read as it is, and never stops a reader | `test_counted_rows.py`, a sweep |

B and C numbers, and A, are in `INDEPENDENT_VALIDATION.md`.

## The central change: one question for every reader

`verify_chain` always reported a row nobody here wrote. Programs read it all the same. Nine readers had nine ideas of what to
believe, and most had none.

`governance/counted_rows.py` asks one question, "did this ledger write this row?", with the verifiers' own functions, so a row
it refuses is a row they report. It has five answers, and what a reader does with those between the first and the last depends on which side is
safe for it:

| Answer | A decision, a list, a precedent row | A revocation | A job that closes something for good |
|---|---|---|---|
| Counted | Used | Used | Used |
| Signed by a retired key, before the current key began | Used | Used | **Not used** |
| Signed by a retired key, after the current key began | Left out | **Used** | **Not used** |
| Signed, and no key here to check it | Used, as before | Used | **Not used** |
| Signed by a key unknown here | Left out | **Used**: an old revocation should still revoke | Left out |
| Not ours | Left out, logged as `SECURITY:` | Left out | Left out |

What did not change: no stored row, no hash, no existing signature, no column. Rows from before signing began count as they did.

## Behaviour that changed, for whoever depends on it

| Before | Now |
|---|---|
| A job with a false decision on file was acknowledged as a duplicate | It is set aside with `episode_not_vouched`, for a person to look at |
| `get_decisions(limit=100)` counted false rows toward the limit | Real ones only. `get_contract_rows` and `get_regulatory_cassette_history` return everything unless given a limit |
| `obligation_supersession.py`, `loan_results.py` and the cohort sweep ran without any key | They close nothing on a signed row they cannot check. Give them `ICEBERG_LEDGER_ATTESTATION_KEY`, or better SIGNET's registry and root key, which cannot sign |
| `get_decision_with_cassette` said `integrity_verified` for a false row | `False`, and a new field `written_by_this_ledger`: true, false, or null when no key is held |
| Named rows of most kinds were signed by name and place (`abv2`) | By content too (`abv3`). Older verifiers already read it |
| A row with a filled column its kind does not hash verified on the primary | A violation |
| An operator could make a replaced SIGNET key current again | The writer refuses: make a new key |
| A whole number in `previous_value` or `applied_value` was hashed as given | As the database returns it: `300000.0`. Rows already written keep their hash |
| `append()` took any body | It refuses one the database would change, like the other writers |
| A new ledger numbered rows in 32 bits | 64 bits, for a new ledger only |
| | `bootstrap_ledger.py` adds two indexes: run it again after the upgrade |
| `signed_digests.py` stopped at a bad row | Names it, prints the rest, exits 1 |

## Architecture review

**Left alone, because it is right.** The cassette contract. CNS as a thin contract package: nothing was pushed into it. The one
chain with one hash function. The separate owner, runtime and read-only logins. The governor as a stop only. The connections as
opt-in seams that never decide.

**Removed.** About 200 lines in which `verify_chain` rebuilt each kind of row in its own way, beside the witness's version. Two
copies of one rule had already drifted apart twice (EV-6, X8). There is one now.

**Would be simpler, and was not done here.** Each needs its own change, and none was part of an attack.

| Observation | Suggestion |
|---|---|
| `ledger_postgres.py` is 5,500 lines: writing, reading, provisioning, verifying | Move verifying and provisioning out, as plain moves, one at a time |
| About 15 writers each assemble, hash and insert a row | One insert function. X2 was one defect repeated in many of them |
| `append()`, the older unsigned path, has no caller outside tests | Retire it behind a marker, as `ATTESTATION_COVERAGE_REVIEW_v1.md` already advises |
| `tracing.py`, `array_ops.py`: nothing in this repository uses them; GSA-815's contract test holds them | Move them there. `OTEL_EXPORTER_OTLP_ENDPOINT` traces nothing here today |
| Both verifiers now share one rebuild function | A shared mistake would be seen by neither. The answer is the independent verifier of `INDEPENDENT_VALIDATION.md`, not a second copy in the product |

**Ownership of authority** is set out in `THREAT_MODEL.md`, section 4. Two places are weaker than they read: a name on an
override is whoever held the API key or typed it, and the letter step has no production caller.
