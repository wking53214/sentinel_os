# Evidence trust: baseline, before any change

January 1, 2027. Written before the first change of this campaign, and not edited after it except where a line says so.
What was done about it, and the scores after, are in the sections that follow the baseline.

**Labels.** EXECUTED: run here, output seen. INSPECTED: read in the code. VERIFIED: two different methods agree. INFERRED:
follows, not run. CLAIMED: a document here says it. UNKNOWN.

## 1. What was examined

| | |
|---|---|
| main | `2982b274d3f66ef5e53fde06c6267dfd9591a129`, as given. It had not advanced |
| Examined | `030056f4b43cc9b2ff961bb460a5775bb64a4713`, the head of pull request #238, which was open and not merged |
| Since main | Four commits, all of #238: production signs through SIGNET and refuses to start without it |
| Other open pull requests | None |
| CI at `030056f` | container, deps and secrets passed. The test job was still running when this was written |

## 2. What was found

| # | Finding | Label | Severity |
|---|---|---|---|
| T1 | **A worker that was taken over can invent a decision nobody submitted.** An event stamped `verified` ("independently observed"), from a source `core_banking:eod` that never spoke, was recorded, signed by SIGNET, passed `verify_chain`, the customer-side walk and the witness checks, and was COUNTED by every program that acts on decisions | EXECUTED | Critical |
| T2 | **It can change a real submission on the way in.** The customer submitted 250,000. The ledger says 90,000, signed. Every check passes, and nothing on the chain disagrees | EXECUTED | Critical |
| T3 | `source` and `provenance` are words in the submitted JSON. Nothing authenticates either, so "verified" means "the submitter typed verified". A system that acts, an AI included, can call its own claim an observation | INSPECTED | High |
| T4 | An event row added with the database password alone passes `verify_chain`, the customer's walk and the row judge. It is named in a report (`unlisted`) that changes no answer | EXECUTED | High |
| T5 | A decision seals the ids of its events and not their content | INSPECTED | Medium |
| T6 | The web entrance knows which API key submitted a case and does not record it. The queue is a Redis any holder of its address can write to | INSPECTED | High |
| T7 | `tools/verify_receipts.py`, the tool an auditor is given, never looks at the floors. A breach `verify_chain` fails is VERIFIED there | INSPECTED | Medium |
| T8 | Revoking a SIGNET key voids all it ever signed, and there is no way to say "from this row on" | CLAIMED, and seen in the code | Medium |
| T9 | SIGNET answers on a local socket only. Signer and writer share a machine, so they share its administrator | INSPECTED | High |
| T10 | On the web, a reviewer is the name of an API key. In a command, it is what the operator typed. Neither is a person | INSPECTED | High |
| T11 | No command rotates or revokes a key in the deployed arrangement, and no such drill was run there | INSPECTED | Medium |

T1, T2 and T4 were run against a real PostgreSQL, a real SIGNET process and the worker's own code, with the mortgage cassette.

## 3. Six different claims

| Claim | At the baseline |
|---|---|
| A record was written | Yes: the chain, and the head anchor |
| It was not modified | Yes, against anyone without the signing path and the anchor |
| A signing key authorized it | Yes: SIGNET |
| A particular source produced the evidence | **No.** The record repeats a name somebody typed |
| The source was authenticated | **No** |
| The event happened | **No, and no design here can show it** |

## 4. Scores before

The previous outside assessment gave 9.6 for engineering quality and 5.8 for production readiness. How it scored each category
is not known here (UNKNOWN), so the lines below are this review's own, in the same categories, with equal weights.
They are two scores. They are not averaged with each other.

| A. Architecture and engineering quality | Before | Why not higher |
|---|---|---|
| 1. Architecture | 9.0 | The writer is trusted for what was submitted. One 5,500-line ledger file |
| 2. Governance integration | 9.3 | |
| 3. CNS integration | 9.5 | |
| 4. Evidence integrity and replay | 8.3 | T1, T2, T4, T5: kept intact, and nobody can say where it came from |
| 5. Twin custody | 9.2 | The twin copies what the writer writes |
| 6. Test infrastructure | 9.5 | |
| 7. Security posture | 8.6 | T3, T6, T9 |
| 8. Documentation accuracy | 8.8 | The threat model's table of controls is older than the code |
| 9. Deployment and product readiness | 7.0 | One machine, no key drill, never deployed |
| **Mean** | **8.8** | Lower than 9.6 because this one counts T1 and T2 against the design, not because something got worse |

| B. Production readiness | Before | Why |
|---|---|---|
| Security boundary enforcement | 7.0 | The key and the owner's login are out of the writer |
| Evidence provenance | 2.0 | T1, T2, T3 |
| Signer isolation | 7.0 | Its own account and key. Same machine |
| Administrative separation | 2.0 | T9 |
| Human authority | 5.0 | A worker cannot sign a person's act. Whoever holds the person account can sign anybody's |
| Operational recovery | 5.0 | Backup is checked. Rotation, revocation and restore were not drilled with SIGNET in place |
| Real integration validation | 4.0 | No real source, AI provider or letter sender |
| Independent assurance | 2.5 | AI reviewers only. No person outside |
| Deployment reproducibility | 6.5 | The compose file is tested in CI |
| **Mean** | **4.6** | |

---

# What was done, and what holds now

January 2, 2027. Code as tested: `d78e494`. The commit after it changes documents, and one comment in a test.

## 5. Ranked weaknesses, and how each is used

T1 to T15 and H1 to H15, with their state, are in `ADVERSARIAL_FINDINGS.md`, section 7. The attacks that mattered most, as trees.
**[x]** closed and tested. **[~]** harder. **[ ]** open.

```
Goal A: have a case believed that nobody submitted
  take over the writer
    [x] type "verified" on an event                       the source did not sign it
    [x] alter, drop or swap a signed event                digest; the whole-case statement lists them all
    [x] replay a case, or put it on another ledger        episode, sequence and ledger name are signed
    [ ] leave a case out                                  a gap in the source's count shows, a cut end does not
    [ ] record a false finding about a true case          the verdict is the writer's own statement
  [ ] take over the source                                its signature is then genuine
  [x] send a case to the queue without a source key
  [ ] any of these where the source floor is off          production does not decide there; elsewhere a choice

Goal B: make a person seem to have approved
  [x] ask SIGNET with the worker's account                refused by account
  [x] use the key that submits cases                      it may not review (step 7)
  [ ] take over the web entrance or the operator account  it signs for everybody who uses it
  [ ] type another operator's name

Goal C: make forged history verify
  [x] the owner's login alone
  [x] the owner's login and a stolen key that was cut     the registry holds the hash of the chain up to the cut
  [x] an older registry                                   MIN_VERSION, required in production
  [~] everything set back together                        SIGNET's log on another machine shows it, if somebody compares
  [ ] both administrators together
```

## 6. The trust model

Six claims, and who can make each one true now:

| Claim | Now | Rests on |
|---|---|---|
| A record was written | Yes | Chain and head anchor |
| It was not modified | Yes | Chain, SIGNET, anchor. Against the writer machine's administrator only with SIGNET elsewhere |
| A key authorized it | Yes | SIGNET, by the account the kernel reports |
| A particular source produced the case | **Yes, with the source floor on** | The source's own Ed25519 key, which never touches Sentinel or SIGNET |
| The source was authenticated | **Yes, with the floor on**: as the holder of that key | The registry, signed by the root key |
| The event happened | **No** | Nothing here can show it. A source that lies, or was taken over, signs a lie that verifies |

## 7. Decisions, and why

| Decision | Instead of | Why |
|---|---|---|
| The source signs, outside SIGNET | One more SIGNET signature | A key the writer's side can ask for says nothing about the source |
| One statement covers the whole case, and lists every event | Each event signed alone | Signed events can be left out. That was H1 |
| A floor that a person's signature turns on | On by default | No real source signs yet, and a default that nothing can meet would be switched off. Put to the owner, who then chose to require it in production (`APPLY_signed_cases_required.md`) |
| A cut that names a row **and the hash of the chain there** | "Revoked at a time" | `timestamp` is in no hash, and a row number alone lets the stretch before it be written again |
| A forwarded socket over SSH to another machine | A network service of our own | No new protocol, and SIGNET is unchanged |
| A split of who may submit and who may review | Personal signatures | The owner chose one account for people (decision 5) |

## 8. What changed

15 commits on `main` @ `d32b9e8`; steps, files and the older tests that were edited: `APPLY_evidence_trust.md`. Interfaces:

- **Row format:** `decision_output` may hold `recorded_event_digests`, `source_statements` and `source_received_at`, in a slot that
  was hashed already. No new column, no changed hash, no older row touched.
- **Registry:** purposes `sentinel-source.<name>` and `sentinel-cut.<key id>`.
- **Settings:** `ICEBERG_REVIEWERS`. **Commands:** `evidence_source.py`, `signet_keys.py`. **Deployment:** `deploy/separate-signer/`.
- **CI:** the recovery drills and the separate signer run in containers on every pull request.

CNS, SIGNET, HERALD, UAI-2, ZTS and Enforcer: not changed, same pins. The readers that act on a decision use one judge, so the
letter step, the obligation jobs and the precedent lists got the new rules without a change of their own. STACK-Kernel's Rust
checker does not know these rules. It was not changed or run.

## 9. Results

EXECUTED on January 1 and 2, 2027. Python 3.12, PostgreSQL 16, 4 processors.

| What | Command | Result |
|---|---|---|
| Whole suite | `pytest . ../tools` in `sentinel_os/`, in 8 parts at once | 3,468 passed, 0 failed, 0 skipped |
| BISG | `SENTINEL_BISG_RESEARCH_MODE=true pytest Tests/test_bisg_estimator.py Tests/test_bisg_estimator_live.py` | 16 passed, 6 skipped: they need the Census Bureau's key and site |
| Attacks on the new controls | `pytest Tests/test_evidence_attacks.py` | 45 passed |
| Boundary, real containers | `scripts/check_compose_boundary.sh` | PASS: 17 attacks on the database refused, the worker cannot sign as a person, an outage and a second bootstrap change nothing |
| Signer on its own machine, containers | `scripts/check_separate_signer.sh` | PASS: root on the writer machine finds no key and no way to one |
| Recovery, 8 drills, containers | `scripts/check_recovery_drills.sh` | PASS |
| ruff, bandit | `ruff check .`; `bandit -q -r . -c bandit.yaml` in `sentinel_os/` | exit 0 |
| CI | on the pull request | see there |

The container checks ran with a stand-in for the base image, because this machine reaches the network through a proxy. CI uses the
real one.

**Key and recovery operations that cannot be undone:** cancelling a key; choosing its cut; `docker compose down -v`; accepting a
shorter chain (it stays on the record for good). `DEPLOYMENT.md` says what each does when it goes wrong.

## 10. Three passes

| Pass | By | Method | Outcome |
|---|---|---|---|
| A | The author of the changes | Every new line, asking what an attacker can put in front of it | Two faults: an odd event id stopped the audit; a wrong name in an error message |
| B | A separate AI agent, twice | Its own attack scripts, with the real login, SIGNET and key files | First round: 15 of 35 cases got through (H1 to H9). Second, on the corrections: five smaller ones (H11 to H15), and **no way to have an unsigned case counted under the floor** |
| C | Another AI agent | A checker written from `ledger_format_v1.md` alone, without reading the code | The same verdict on 652 of 652 ledgers, 448 of them altered, 204 sound. Its questions led to H10 and to a dozen gaps filled in the document |

**How independent.** A is not. B and C did not write the code and did not see each other's work, but they are the same kind of AI,
were briefed by the author, and may share its blind spots. C's checker was written before steps 9 to 11, then changed from the
document by its own author. 105 of the 652 ledgers are refused by both at a different row: each names the first fault its
own order meets. **No person and no outside firm has checked any of this.**

## 11. What each guarantee rests on

| Guarantee | Enforced by | Shown by a test | Checked another way | Assumed |
|---|---|---|---|---|
| The restricted login cannot change or remove a row | PostgreSQL | Yes | | |
| The worker holds no signing key | Deployment (accounts, volumes); the writer refuses otherwise in production | In containers | | The worker is not root |
| The worker cannot sign as a person | SIGNET, by account | In containers | | Accounts are set up as in the compose file |
| A case was signed by its source | Code, **if the floor is on** | Yes | Pass C | The source guards its key |
| Every event is the one that was judged | Code | Yes | Pass C | |
| A cancelled key's later rows do not count | Code and the root key | Yes | Pass C | Checkers have the newest registry |
| A cut end of the chain is seen | The anchor; SIGNET's log | In containers | | Somebody keeps and compares them |
| The writer's administrator cannot sign | Deployment: a second machine | Between containers on one host | | Two people really run the two |
| A named person was there | **Nothing** | | | All of it |
| The case is true | **Nothing** | | | All of it |

## 12. Scores after

The same categories, equal weights and the same reviewer as in section 4. They are two scores and are not averaged.

| A. Architecture and engineering quality | Before | After | Why |
|---|---|---|---|
| 1. Architecture | 9.0 | 9.2 | The writer is no longer the only witness to a case. The ledger file is still one of 5,700 lines |
| 2. Governance integration | 9.3 | 9.3 | Not touched |
| 3. CNS integration | 9.5 | 9.5 | Not touched |
| 4. Evidence integrity and replay | 8.3 | 9.2 | T1, T2, T4, T5 and replay closed with the floor on. It is off by default |
| 5. Twin custody | 9.2 | 9.4 | The customer's detector checks signatures |
| 6. Test infrastructure | 9.5 | 9.6 | 45 attacks kept as tests, drills in CI |
| 7. Security posture | 8.6 | 9.1 | 29 findings closed or reduced. That 15 of them were in this campaign's own work is a reason for caution |
| 8. Documentation accuracy | 8.8 | 9.2 | The format document was enough to write a second checker |
| 9. Deployment and product readiness | 7.0 | 7.6 | Key changes and recovery are drilled. Never deployed |
| **Mean** | **8.8** | **9.1** | |

| B. Production readiness | Before | After | Why |
|---|---|---|---|
| Security boundary enforcement | 7.0 | 8.5 | Attacked in containers, in CI |
| Evidence provenance | 2.0 | 6.5 | Built and attacked. Off by default, and no real source has signed anything |
| Signer isolation | 7.0 | 8.0 | Runs on its own machine, keys can be changed and cancelled |
| Administrative separation | 2.0 | 5.0 | Possible and tested between containers. Nobody has run it as two people |
| Human authority | 5.0 | 5.5 | Submitting and reviewing are apart. A name is still a key or typed |
| Operational recovery | 5.0 | 7.5 | Eight drills. No drill by an operator on real machines |
| Real integration validation | 4.0 | 4.0 | No real source, AI provider or letter sender |
| Independent assurance | 2.5 | 2.5 | Still no person outside |
| Deployment reproducibility | 6.5 | 7.5 | Three container checks in CI |
| **Mean** | **4.6** | **6.1** | **Not ready for production.** The three lowest lines need people, not code |

## 13. Not proven

- That any case is true, or that a named person took part.
- Two real machines under two administrators. A real source system. A real AI provider. Days of running. A real restore by an
  operator. Kubernetes.
- That no hole of this kind is left. The first round of attack found nine after the author's own tests had passed, and the
  second found five more.
- The corrections of step 11 against a separate attacker.
- The rest is in `PRODUCTION_READINESS.md`, "Residual risks".
