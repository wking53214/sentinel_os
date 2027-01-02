# Independent validation, January 1, 2027

**This is the record of the trust review, on `f24c9e9`.** The later campaign, with its own three passes, is in
`EVIDENCE_TRUST_REPORT.md`, sections 9 and 10.

Three passes over the corrected code, each with a different method, then what was run. Code as tested: `f24c9e9`, except
where a line says otherwise. Commits after it change documents only.

**How independent.** Pass A was made by the reviewer who wrote the corrections. Passes B and C were made by two separate AI
agents, each in its own copy, told to trust neither the author's comments nor the commit messages. Their briefs did name the
areas to attack. Pass C wrote its own checker and shares no code with the product. All three are the same kind of reviewer and
may share a blind spot.
**No person and no outside firm has checked this.** That is a production blocker, not a formality.

## Pass A: the change, read against its intent

Method: every line of the product difference from `main`, asking what an attacker can put in front of each new line.

| Found | State |
|---|---|
| A1. A `floor_policy` row with an empty body, signed with a made-up key, stopped the floor look-up | Fixed, Step 13 |
| A2. A disclosure row no program can read stopped the check before a letter | Fixed, Step 13 |
| A3. **One decision whose body is a bare number stopped `verify_chain`, so there was no report at all.** So did `get_entries`, the unscored list and `reconstruct_decision` | Fixed, Step 13 |
| A4. A decision whose episode id is a number stopped the loan results job | Fixed, Step 13 |

A1 and A2 were seen by reading. A3 and A4 came from the sweep they led to: 26 kinds of row and the older shape, 13 bodies, 3
columns, 1,053 rows, unsigned and then signed with a made-up key, against every reader and all three verifiers. A slightly
smaller sweep is now a test.

**A3 is a warning.** The fault was there before this review. Pass B had named the helper that causes it (B10 below), and only
the cases it had written down were corrected, not the cause. 3,232 tests passed over it. Expect more of its kind in code not
swept this way.

## Pass B: attack

Method: an adversary with each of the logins and keys in `THREAT_MODEL.md`, writing its own scripts.

It attacked Step 5 (`923781a`) and found 15 things. Its scripts ran again on Step 11 (`9257b12`).

| | Severity | Found | Now |
|---|---|---|---|
| B1 | High | Going back to an earlier SIGNET key, and then on again, condemned honest rows | The writer refuses to go back and says to make a new key |
| B2 | High | A retired shared key still made decisions, floors and overrides that counted | Not counted once the current key has signed. Its revocations still hold, on purpose |
| B3 | High | One marker no program can read stopped two jobs for good. New in Step 5 | Jobs read past it |
| B4 | High | 20 markers of 20 MB took a duplicate check from 4 ms to 953 ms and the worker to 894 MB. New in Step 5 | 2 ms, 99 MB |
| B5 | Medium | 4,000 false bar rows cost each decision 1.1 s under the lock. 2,000 false decisions made one list take 9.8 s. New in Step 5 | 153 ms once, then 12 ms. 0.34 s |
| B6 | Medium | Rows committed out of order let a long-running reader count a replaced key's row for good | Both readers agree |
| B7 | Medium | A replaced key counts between the new registry and the new key's first row | **Stays** |
| B8 | Medium | A signer at its rate limit sent every job to dead letter | One attempt for each outage, one more at a stop. None lost |
| B9 | Medium | Readers that were missed: a false correction blocked the real one, a false row set a floor for an honest one, a false score hid a run, and four more | Fixed, except: an **unnamed** false score still hides a run, `recorded_event_ids` still takes an id at its word, and `reconstruct_decision` (which nothing calls) does not ask who wrote the row |
| B10 | Medium | The three checkers disagreed on 23 of 2,000 odd rows | Fixed for each case at the time. **The cause was fixed only in Step 13** |
| B11 | Medium | Revoking a SIGNET key drops the honest decisions it signed | Stayed. Since then a key can be cancelled from a chosen row on (`APPLY_evidence_trust.md`) |
| B12 | Medium | An older registry works in every fresh process | **Stays** unless `MIN_VERSION` is set, as production requires since |
| B13 | Low | On a ledger in development mode, without a key, one false marker makes later decisions uncounted | **Stays.** Production refuses to run without a key |
| B14 | Low | Each outside call that is late leaves a thread and a connection behind | **Stays**: 20 late calls left 20. The breaker opens after 5 in a row |
| B15 | Low | A new test set a floor with a misspelt level, so it could not fail | Fixed |

Also **stays**: whoever holds a key that was listed and then revoked, and the restricted login, can force one more rotation. The
writer stops and says so.

40 rounds of concurrent readers and writers gave no error. A frozen signer left no signature without its row.

## Pass C: a checker written from the documents

Method: read only the documents, write a verifier, compare it with the product's three on honest and altered ledgers.

- **The documents were not enough.** From them alone it rebuilt 14 of 69, 7 of 37 and 21 of 101 rows. `ledger_format_v1.md` was
  written from what it had to find out, and a test holds the code to that document.
- Once it knew the format it agreed with the product on 207 of 207 honest rows, and then on 8,627 rows of random content.
- 13,761 single changes: 5,201 went unnoticed, all in the columns listed as covered by no hash. None was unexplained. After
  the corrections, 4,202 new changes: 1,668 unnoticed, same columns, none unexplained.

| Found | State |
|---|---|
| C1. A whole number in two number columns, or `-0.0`, made an honest row fail: 2,004 of 11,473 random rows | Fixed, Step 10 |
| C2. The offline tool stopped at a malformed anchor | Fixed, Step 10 |
| C3. The offline tool checks no floors, and accepts a retired key if it is listed as trusted | Documented in `AUDIT_PLAYBOOK.md`. It checks the floors since `APPLY_evidence_trust.md` |
| C4. The documents called more columns protected than are | Corrected |
| C5. Nobody can check one decision alone: it takes the whole export | **Too strong, tested afterwards.** A row signed through SIGNET checks out alone, and an altered one does not. A decision that was corrected since also checks out alone, so a receipt must say that it does not show this. To be built (decision 8) |
| C6. With a shared key, an outsider who can check can also forge | **Stays.** SIGNET answers it |

Not tried by it: SIGNET on another machine, the web routes, the queue, the customer's twin service, concurrency.

## Where the passes disagreed

| Question | Settled by |
|---|---|
| Should a retired key's rows stop counting everywhere? The first correction said yes, and an older test failed: a real revocation stopped holding | The test was right. A retired key's later rows are left out of decisions, and its revocations still hold |
| Is a decision with its gate record removed `UNATTESTED` or `UNGATED`? | The first fault in both verifiers is the signature. They now agree |
| Is the documents' word "every column is hash chained" true? Author: yes. Pass C: no | Pass C, with 5,201 examples. Documents corrected |
| Was the code ready after pass B and C? | No: pass A then found A3 |

## Test report

Python 3.12, PostgreSQL 16, Redis, Linux, 4 processors. Each part had its own database.

| What | Command | Commit | Result |
|---|---|---|---|
| Whole suite, product and tools | `pytest . ../tools`, in 8 parts at once | `f24c9e9` | 3,238 passed, 0 failed, 0 skipped. 3 minutes, exit 0 in each part |
| BISG | `SENTINEL_BISG_RESEARCH_MODE=true pytest Tests/test_bisg_estimator.py Tests/test_bisg_estimator_live.py` | `f24c9e9` | 16 passed, 0 failed, 6 skipped: they need a Census key and its site |
| Whole suite before Step 13 | the same | `080e630` | 3,232 passed, 0 failed, 0 skipped |
| ruff | `ruff check ..` | `f24c9e9` | exit 0 |
| bandit | `bandit -q -r . -c bandit.yaml` | `f24c9e9` | exit 0 |
| Step 13's tests on the code before it | `pytest Tests/test_counted_rows.py -k "odd_shape or no_body or nobody_can_read"` | `080e630` | 4 of 7 fail, as they should |
| Faults put in on purpose, Steps 1 to 12 | one at a time, the tests of that part | each step | 25 of 26 noticed in the end. Two needed a new test first. The last changes nothing a user can see |
| Random rows, primary against twin against offline tool | 2,700 rows, three seeds | Step 9 | 0 disagreements |
| Against today's `main` of five sibling repositories | whole suite | `52310f7` | 2,769 passed, 22 skipped, 6 failed: all 6 check that the installed commit is the pinned one |
| GSA-815 on this ledger code and on its own pin | its suite | Step 5 | 427 passed, 3 skipped, on both |

**Not run:** a real AI provider; SIGNET, the twin or the database on a second machine; a run lasting days; Kubernetes; a real
mail sender; the upgrade of a ledger with production data, since there is none; the built container with these changes, which
CI does on the pull request.
