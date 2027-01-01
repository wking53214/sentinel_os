# Production readiness, January 1, 2027

**Not ready for production. Conditionally ready for a supervised pilot in which no real outcome depends on it.** Code assessed:
`f24c9e9`. Baseline: `52310f7`.

## Executive summary

**What was broken?** The ledger could tell a false row from a real one, and the programs that act on rows never asked. Whoever
held the worker's database password could, with one row, close a real lending obligation for good or make a real job vanish.
One malformed row could stop the whole integrity check. A denial letter could go out for a decision a person had overruled.
A frozen signer could send jobs to dead letter.

**What was fixed?** Every reader now asks one question first: did this ledger write this row? Every named row is signed over
its content. All three checkers share one reading of a row and name the same one first. A replaced signing key no longer
counts. Letters, figures and AI answers are checked more strictly. Outside calls have a real time limit.

**What was proved?** Under test, on one machine: the attacks above fail. A checker written by somebody else, from the
documents and then the code, agrees with ours on 8,627 random rows. 1,053 malformed rows stop no reader.

**What could not be proved?** Anything about two machines, a real AI provider, days of running, or production data. And that
no fault remains: the last reading still found a serious one after 3,232 tests had passed.

**What remains dangerous?** A writer that was taken over can have any false record signed, a person's approval included, and
every check passes. One database password can stop all writing. Everything on one machine falls with that machine.

**What needs the owner?** Section 4.

## 1. Scorecard

| Category | Weight | Before | After | Change | Evidence for the score after |
|---|---|---|---|---|---|
| Core architecture | 15% | 8.0 | 8.5 | +0.5 | One rebuild of a row in place of two that had drifted apart. The ledger file is still 5,500 lines and 15 writers each insert for themselves |
| Evidence authenticity | 15% | 5.5 | 7.5 | +2.0 | EV-1, 2, 7 and 8 reproduced, fixed, run again. Three kinds still carry no signature; one login can break the chain's next link (EV-4) |
| Cryptographic assurance | 15% | 6.5 | 7.5 | +1.0 | Content signed for every named row, replaced keys refused, a second verifier agrees. The default is still a shared key, and SIGNET signs what it is asked |
| Database security | 10% | 8.0 | 8.5 | +0.5 | About 90 attacks by three logins refused. A held lock still stops writing |
| Governance and authority separation | 15% | 6.5 | 7.5 | +1.0 | An AI answer can only stop. Overrides now stop a letter. A name still proves a key, not a person, and the letter step has no production caller |
| Applicant-side verifiability | 10% | 5.0 | 6.0 | +1.0 | The format is written down and tested. An applicant still cannot check one decision without the whole ledger |
| Cross-repository interoperability | 5% | 7.5 | 8.0 | +0.5 | Sibling failures end in a refusal or a finding. Two pins should move; GSA-815 is behind |
| Operational and deployment readiness | 10% | 4.5 | 5.5 | +1.0 | Hangs and lost jobs fixed. No schedule for the checks, no second machine, no long run, never deployed |
| Test quality and independent assurance | 5% | 7.5 | 8.0 | +0.5 | Attack, fault and sweep tests. No person outside has looked |
| **Weighted total** | | **6.5** | **7.5** | **+1.0** | 6.48 and 7.45 before rounding |

An earlier outside assessment gave 9.8. It scored the quality of a change and its tests. This one scores whether the system
holds when a part of it is hostile, which is a harder question, so the two numbers do not compare.

## 2. Critical weaknesses that remain

| # | Weakness | Who can use it |
|---|---|---|
| 1 | Any false record can be signed, approvals and overrides included. SIGNET records it and does not judge it | Whoever takes over the writer |
| 2 | Ledger, anchor and signer log set back together pass every check | Whoever runs the machine or its backups |
| 3 | Writing can be stopped: by holding the lock, or by a row that breaks the next link, which then stays as a finding for good | Anybody with the worker's database login |
| 4 | With the shared key, whoever can check can also forge | Everybody given the key |
| 5 | Harm events without a name, shadow runs and scores without a name, and observed events are not signed | Anybody with the worker's database login |

## 3. Production blockers

1. No review by a person outside the project.
2. SIGNET is off by default, and was never run on a machine of its own.
3. Worker and web entrance share one signing account, so the worker can sign for a person.
4. Nothing runs the checks on a schedule or keeps anchors somewhere else.
5. No run with a real AI provider, real volume, or for longer than hours.
6. The letter step is not connected to anything that sends letters.
7. COMPLIANCE.md's legal mappings have had no lawyer's review.

**For a supervised pilot:** turn SIGNET on with its own account, set `MIN_VERSION`, run `verify_ledger.py` and the comparison with
SIGNET's log every day, copy each anchor off the machine, and have a person decide every real case without relying on this.

## 4. Decisions only the owner can make

| Decision | Choices | Recommended, and its weak spot |
|---|---|---|
| Kind of signature | Shared key, or a key pair (SIGNET) | Key pair. One more program to run |
| Where the signer runs | Beside the writer, or on a machine others run | Build for the second, prove it as the first. Until it moves it separates programs, not people |
| When the signer is down | Stop, or write and sign later | Stop. An outage stops decisions |
| Rows from before | Leave and mark, sign again in a file, or start over | Leave and mark. Old rows stay weaker |
| Who holds and turns keys | Writer's team, separate people, or a custodian | Separate people, two for a change. Needs two people |
| Separate signing accounts for worker and web entrance | Yes, or as now | Yes: it ends forged approvals. A change to the deployment |
| A trigger that checks the link at insert (EV-4) | Yes, or as now | Yes. Needs the owner login once, and costs a little on each write |
| Row numbers of an existing ledger (S2) | Widen, or leave | Widen before any real use. The table is locked while it runs |
| Revoking a key fails its honest rows | As now, or "revoked from row N" | The second. It trusts somebody to name N |
| A proof for one decision | Build it, or hand over the export | Build it before applicants are promised a check. New format |
| Sign harm, shadow and observed kinds | Yes, or as now | Harm events first. Older checkers must be upgraded before |
| A misspelt strictness setting, and a missing `MIN_VERSION`, in production | Refuse to start, or warn | Refuse. A typing error then stops the service |

## 5. Final commit

Code: `f24c9e9`. The branch's later commits hold documents only; the pull request names its last one.
