# Production readiness, January 2, 2027

**Not ready for production. Ready for a supervised pilot in which no real outcome depends on it.** Code assessed: `d78e494`,
and decision 11 below, built after it. The scores were not taken again.
How it was tested, and the two scorecards in full: `EVIDENCE_TRUST_REPORT.md`.

| | Before this campaign | Now |
|---|---|---|
| Architecture and engineering quality (nine categories) | 8.8 | 9.1 |
| Production readiness (nine categories) | 4.6 | 6.1 |

They answer different questions and are not averaged. Both are this review's own. An outside assessment before it gave 9.6 and
5.8, and how it scored each category is not known here.

## 1. In short

**What was broken?** Sentinel kept a record intact and could not say where it came from. A writer that was taken over could invent
a case, or change a real one, and have it signed, marked "verified" and passed by every check.

**What was fixed?** The system a case comes from can sign it, with a key Sentinel never holds, and a person can require that.
Then a case nobody signed, or one that was altered, is refused by the worker and named by every checker. A stolen key can be
cancelled from a chosen row on. The signer can run on another machine. A key that submits cases cannot review them.

**What was proved?** That those attacks fail, against a real database and a real signer, in tests that stay. A second AI attacked
it twice and found fourteen holes, all closed and kept as tests. Another wrote a checker from the document alone, and
it agrees on 652 of 652 ledgers.

**What could not be proved?** That a case is true. That a named person was there. Anything about two real machines, two real
administrators, a real source, a real AI provider, or days of running.

**What remains dangerous?** No real source signs yet, so nothing shows the signed path working with one. Production no longer runs
without the source floor (decision 11). Outside production it is still a choice, and without it a writer that was taken over can
invent a case.

## 2. Residual risks

| # | Risk | Who can use it | What limits it |
|---|---|---|---|
| 1 | The writer is taken over **before** the source floor is recorded, or a ledger runs outside the production profile without it | Whoever takes over the writer | In production nothing is decided before the floor (decision 11). A taken-over program does not obey that, and a checker has no objection to an unsigned decision from before the floor row: look for one when you record it |
| 2 | A source that lies, or was taken over, signs false cases that verify | The source | Nothing here. Its name is on them |
| 3 | A case left out or held back | The writer, or whoever holds the queue | A gap in the source's count. A cut at the end does not show: compare with the source |
| 4 | Sentinel's own finding misstated about a true case | The writer | The case is sealed, so it can be judged again |
| 5 | A review in another person's name | Whoever holds the web entrance, the operator account or a reviewer's API key | Separate accounts. Personal signatures were not chosen |
| 6 | Signer and writer under one administrator | That administrator | `deploy/separate-signer/`, if two people run it |
| 7 | Ledger, anchor and signer log set back together | Both administrators, or one where there is one | A copy held by the customer |
| 8 | Writing stopped: a held lock, a crowded signer, the shared head-anchor allowance, thousands of false rows | The worker's login or account | Stops, and loses nothing |
| 9 | A cut chosen too late lets some forged rows count; too early drops honest ones | | Choose from a copy the thief could not reach |
| 10 | A checker with an old registry believes a cancelled key | | `MIN_VERSION`, by hand, everywhere |
| 11 | The queue has no password inside the compose network | Any container there | With the floor on, a forged case is refused |
| 12 | Conflicting reviews by one reviewer are all kept, and none can be taken back | A reviewer | Nothing acts on them yet |
| 13 | The root key is held by one person | That person, or a thief | Offline. Two people before real customers (decision 4) |
| 14 | STACK-Kernel's Rust checker does not know the new rules | | Use the checkers here |
| 15 | Harm events and shadow runs without a name are unsigned | The worker's login | Nothing in Sentinel writes them yet |
| 16 | Every dependency runs inside the worker | A hostile release | Pinned versions |

## 3. Production blockers

1. No review by a person outside the project.
2. No real source signs. Since decision 11 that also keeps the worker from starting in production.
3. Signer and writer were never run on two real machines by two people.
4. Nothing runs the checks on a schedule, or keeps anchors and SIGNET's log somewhere else.
5. No run with a real AI provider, real volume, or for longer than hours.
6. The web entrance has no signing of its own in the compose file, so it records no human review there.
7. The letter step is not connected to anything that sends letters.
8. COMPLIANCE.md's legal mappings have had no lawyer's review.

**For a supervised pilot:** have the source sign, require it (the worker waits for that), run SIGNET as the compose file does, run
`verify_ledger.py` and the comparison with SIGNET's log every day, copy each anchor off the machine, and have a person decide every
real case without relying on this.

## 4. The owner's decisions

Made on January 1, 2027. Each recommendation was attacked before it was put to the owner, and nine of the first twelve changed.
**Built since:** numbers 5, 6 and 10 (`APPLY_link_people_settings.md`), number 1 (`APPLY_signet_required.md`), and numbers 2, 7
and the first half of 9 (`APPLY_evidence_trust.md`). Number 11 was made and built on January 1, after the others
(`APPLY_signed_cases_required.md`). Number 3 is how it always worked. **Not built:** number 8, the two people of
number 4, and the harm and shadow kinds of number 9.

| | Decision | Chosen | What it does not do |
|---|---|---|---|
| 1 | Kind of signature | SIGNET's key pair, required in production | SIGNET still signs a false record it is asked to sign |
| 2 | Where the signer runs | One machine for a pilot, a separate one before real customers | Built and tested between containers. Two real machines and two people are still to be had |
| 3 | When the signer is down | Stop until it is back | An outage stops decisions |
| 4 | Who holds the root key | The owner now, offline. Two people before real customers | SIGNET cannot require two people for its registry: a procedure, or new work there |
| 5 | Signing accounts | One for human approvals, another for the worker | A web entrance that was taken over still forges an approval |
| 6 | The link checked at insert (EV-4) | Yes, **under the append lock** | The worker's login can still add junk rows and hold the lock |
| 7 | Revoking a stolen key | From a chosen row on, approved with the root key | A row chosen too late lets some forgeries count |
| 8 | A receipt for one decision | Built before applicants are promised a check | It cannot show a later correction, and a whole row shows the lender's rules |
| 9 | Kinds not signed yet | Observed events first, then harm and shadow kinds once something writes them | An event is sealed in its signed decision, and signed by its source where the floor is on |
| 10 | A safety setting missing or misspelt in production | Refuse to start | A setting that is present but old still passes |
| 11 | Cases nobody signed, in production | Refused: no worker and no decision until a person requires signatures | No customer goes live before their system can sign. A signed case may still be false |

**Dropped.** What to do with rows from before, and with 32-bit row numbers. The owner says no ledger is running outside tests, and
a new one starts with SIGNET and 64-bit numbers.

**What the red team ran** (EXECUTED, on `f24c9e9`, throwaway scripts):

- Number 6 as first recommended, a trigger that only compares the link, **did not stop EV-4**: the honest row still broke and
  writing stopped. With the append lock taken first, the honest row waited and was written. Under it a row with a wrong link was
  refused. A row with a right link and a wrong hash was accepted and reported. A held lock stopped writing until it was let go.
- Number 5: the worker's account recorded an approval in a reviewer's name, and every check passed.
- Number 8: as in C5 of `INDEPENDENT_VALIDATION.md`.

## 5. The earlier scorecard

Of the trust review of January 1, on `f24c9e9`, with its own categories and weights. Kept as it was; not taken again.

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
