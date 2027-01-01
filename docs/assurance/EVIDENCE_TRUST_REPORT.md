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
