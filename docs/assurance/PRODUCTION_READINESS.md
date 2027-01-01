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
| Applicant-side verifiability | 10% | 5.0 | 6.0 | +1.0 | The format is written down and tested. An applicant still cannot learn, without the whole ledger, whether a decision is in force |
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
| 3 | Writing can be stopped by holding the lock, or by changing the login's own password or settings until the owner sets them back. A junk row with a right link and a wrong hash can be added, and then stays as a finding for good | Anybody with the worker's database login |
| 4 | With the shared key, whoever can check can also forge | Everybody given the key |
| 5 | Harm events without a name, shadow runs and scores without a name, and observed events are not signed | Anybody with the worker's database login |

## 3. Production blockers

1. No review by a person outside the project.
2. SIGNET was never run on a machine of its own. (It was also off by default: production requires it since
   `APPLY_signet_required.md`.)
3. The worker and the web entrance need accounts of their own for the signer. The code asks for it since step 2 of
   `APPLY_link_people_settings.md`, and the compose file gives the worker, SIGNET and people's commands one each. It does not
   set up signing at the web entrance.
4. Nothing runs the checks on a schedule or keeps anchors somewhere else.
5. No run with a real AI provider, real volume, or for longer than hours.
6. The letter step is not connected to anything that sends letters.
7. COMPLIANCE.md's legal mappings have had no lawyer's review.

**For a supervised pilot:** run SIGNET under its own account, as the compose file does, run `verify_ledger.py` and the comparison with
SIGNET's log every day, copy each anchor off the machine, and have a person decide every real case without relying on this.

## 4. The owner's decisions

Made on January 1, 2027. Each recommendation was attacked before it was put to the owner, and nine of the first twelve changed.
**Built since: numbers 5, 6 and 10 (`APPLY_link_people_settings.md`), and number 1 (`APPLY_signet_required.md`).** Number 3 is
how it always worked. The others are decided and not built. The scores in section 1 are from before and were not taken again.

| | Decision | Chosen | What it does not do |
|---|---|---|---|
| 1 | Kind of signature | SIGNET's key pair, required in production | SIGNET still signs a false record it is asked to sign |
| 2 | Where the signer runs | One machine for a pilot, a separate one before real customers | The connection works on one machine only today |
| 3 | When the signer is down | Stop until it is back | An outage stops decisions |
| 4 | Who holds the root key | The owner now, offline. Two people before real customers | SIGNET cannot require two people for its registry: a procedure, or new work there |
| 5 | Signing accounts | One for human approvals, another for the worker | A web entrance that was taken over still forges an approval |
| 6 | The link checked at insert (EV-4) | Yes, **under the append lock** | The worker's login can still add junk rows and hold the lock |
| 7 | Revoking a stolen key | From a chosen row on, approved with the root key | A row chosen too late lets some forgeries count |
| 8 | A receipt for one decision | Built before applicants are promised a check | It cannot show a later correction, and a whole row shows the lender's rules |
| 9 | Kinds not signed yet | Observed events first, then harm and shadow kinds once something writes them | Every checker upgrades first |
| 10 | A safety setting missing or misspelt in production | Refuse to start | A setting that is present but old still passes |

**Dropped.** What to do with rows from before, and with 32-bit row numbers. The owner says no ledger is running outside tests, and
a new one starts with SIGNET and 64-bit numbers.

**What the red team ran** (EXECUTED, on `f24c9e9`, throwaway scripts):

- Number 6 as first recommended, a trigger that only compares the link, **did not stop EV-4**: the honest row still broke and
  writing stopped. With the append lock taken first, the honest row waited and was written. Under it a row with a wrong link was
  refused. A row with a right link and a wrong hash was accepted and reported. A held lock stopped writing until it was let go.
- Number 5: the worker's account recorded an approval in a reviewer's name, and every check passed.
- Number 8: as in C5 of `INDEPENDENT_VALIDATION.md`.

## 5. Final commit

Code: `f24c9e9`. The branch's later commits hold documents only; the pull request names its last one.
