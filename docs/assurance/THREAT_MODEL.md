# Threat model, January 1, 2027

Who could attack a Sentinel deployment, what each can do after this review's changes, and why each control is or is not
there. What was tried is in `ADVERSARIAL_FINDINGS.md`.

**How to read the claims.** GUARANTEED: enforced by code or infrastructure. DEMONSTRATED: tested directly, under the stated
conditions. CLAIMED: described and not shown. INFERRED: follows and was not tested. UNKNOWN. FAILED.

## 1. What is protected, and from what

Sentinel keeps evidence. The goods to protect are, in this order: a record that was written stays as written; a record nobody
here wrote is not believed; nothing that acts on records acts on one of those; and somebody outside can find out without
taking the operator's word.

It does not protect the **truth** of a record. A false statement, properly recorded and signed, is a well-kept false
statement. It does not decide, and a recorded AI answer has no authority.

## 2. Who

| | Holds | Example |
|---|---|---|
| **R** | The restricted database login, and no key | A leaked worker password |
| **O** | The database owner's login, and no key | A database administrator |
| **K** | The current shared signing key, and R | Somebody who took over the writer, without SIGNET |
| **W** | The writer itself, with SIGNET in use: its account, its login, its access to SIGNET, and no key | The same, with SIGNET |
| **Q** | A signing key that was replaced, retired or revoked, and R | A former employee, an old backup |
| **F** | The power to slow, freeze or crowd SIGNET, the governor or the AI reviewer | Any account on the machine; a provider |
| **S** | Whoever submits jobs | The lender's own system |
| **M** | The AI model's answer | A provider, or text planted in a file |
| **H** | The machine, as its administrator | |

## 3. What each can do

| | Cannot | Still can |
|---|---|---|
| **R** | Change, remove or renumber a row, switch a protection off, give itself rights (GUARANTEED by PostgreSQL; DEMONSTRATED, about 90 attacks by three logins). Have a false row of a **signed** kind counted by a program (DEMONSTRATED for each reader listed in the findings) | Add rows, which fail verification for good and cannot be removed. Add rows of kinds that carry no signature. Stop writing: hold the append lock, or change its own password or settings until the owner sets them back |
| **O** | Make a rewritten signed row verify (DEMONSTRATED). Cut the end off unseen, if the anchor file is out of reach | Change `timestamp`, `call_sid` and every column a kind only shows and does not hash (`ledger_format_v1.md`, section 7), and rows signed by name only, where no later signature or anchor shows it. Destroy the ledger |
| **K** | Rewrite rows the customer's twin already holds without the twin differing (DEMONSTRATED) | **Everything else.** Write any false record in anybody's name. With O as well: rewrite all history, and every check here passes |
| **W** | Take the key (GUARANTEED when SIGNET has its own account). Rewrite a signed row without a trace in SIGNET's log (DEMONSTRATED) | Have any false row signed. **A person's approval, override or revocation is included** unless SIGNET gives those a purpose the writer's account may not use (`APPLY_link_people_settings.md`). Every check passes, and the log and ledger match |
| **Q** | Have a new decision, floor or list entry counted once the next key has signed one (DEMONSTRATED) | Have one counted in the time between the replacement and the new key's first row. Revoke a reviewer: an old revocation holds, on purpose. With a listed key that was revoked, stop the writer until a new key is made |
| **F** | Cause a job to be lost (DEMONSTRATED for a frozen and a crowded SIGNET). Hold a worker past the time limit | Stop new decisions for as long as it lasts. This is the fail-closed choice, and the cost of it |
| **S** | Skip the figure check or the AI review by leaving the outcome out of the request (DEMONSTRATED) | Keep a case from the governor that way: it counts issues, and a denial that differs from nothing asked for is not one. Submit a false case. Nothing here sees the real file, only what was signed by the submitter's key |
| **M** | Approve, deny, release or override anything. Lose a decision through a malformed answer (DEMONSTRATED) | Miss a problem. Raise a false concern, which in `block` mode withholds a decision |
| **H** | | Everything, to every program on the machine, SIGNET included |

## 4. Where authority is used

| Step | Who decides | Enforced where |
|---|---|---|
| The rules a decision is held to | Whoever writes and installs the cassette | Its content is bound on the chain to its label |
| The decision itself | The customer's system. Sentinel records it | |
| Approve or withhold a flagged decision | The governor, an AI model, **as a stop only**: anything but a clean "safe" is recorded not approved | `governance_harness.py`. It sees counts, not the case |
| Override, escalate, supersede | A named person, through an authenticated route or command | On the web routes the name belongs to the API key used. In a command it is what the operator typed. Nothing shows that the person was there |
| Release a letter | The issuer of an Enforcer grant, outside this repository | `letter_release.py` and ZTS. **Nothing in this repository calls it in production** |
| Revoke a reviewer, raise a floor | An operator with the command and a signing path | Signed, and the signature proves which program asked, not who |

An AI answer cannot approve or release. `governance_approved` is true when no governor was needed; a reader must look at
`governed` as well, and the letter check now shows both to the approver.

## 5. SIGNET: which controls, and why

What SIGNET gives today: the key is out of the writer, only listed accounts may ask, each signature is tied to one ledger,
position, kind and content, and each is logged where the writer cannot edit. It does **not** judge what it signs.

| Control | Stops an attack that was shown? | Decision |
|---|---|---|
| Ledger identity binding | Yes | Already there (the label) |
| Caller authorization by purpose | Yes, if purposes are split | There in SIGNET. Sentinel uses one purpose for every row kind |
| Record-kind allowlist | **Yes: forged acts of people.** The most valuable one left | Not built: it needs separate accounts for the worker and the ingress, which share one today. **Owner decision** |
| A replaced key stops counting | Yes | **Built**, in every verifier |
| A revoked key does not bring an older one back | Yes | **Built** |
| Registry rollback | Yes | Built for a running process. Across restarts it is `MIN_VERSION`. **Owner decision** whether production must set it |
| One time limit for a signature | Yes | **Built**, in Sentinel |
| Connection share per account | Yes | SIGNET has it. Documented, operator sets it |
| Monotonic head, expected head | Yes: re-sealed shorter chains | Not built. It turns a stray row into a stop. **Owner decision** (outage policy) |
| Content-schema validation | No: a false row is well formed | Not recommended |
| Replay protection | Only noise: a replay adds no valid row | Not recommended now |
| Rate limits | Flooding only | SIGNET has them, operator sets them |
| Two people for a key rotation | No attack shown | **Owner decision** |

## 6. Same machine or not

| | SIGNET on the writer's machine | On another machine, run by somebody else |
|---|---|---|
| A taken-over writer cannot read the key | DEMONSTRATED (separate accounts) | UNKNOWN: not supported. SIGNET answers on a local socket, and this was never tried across machines |
| The machine's or Docker's administrator cannot | **FAILED**: they hold both | INFERRED, if the administrators really differ |
| The database administrator alone cannot rewrite unseen | DEMONSTRATED | |
| Whoever restores backups cannot roll back unseen | **FAILED**: ledger, anchor and log set back together pass every check | INFERRED, with off-host checkpoints, which are not set up |

So: today SIGNET separates **programs**, not **administrators**. Nothing in this repository gives administrative
independence, and no document here should say it does.

## 7. Assumptions

- The machine's administrator, and whoever can read its secrets, are trusted. Everything in section 3 rests on it.
- The clock is right. `timestamp` is not in any hash.
- The customer keeps the twin's key and read token away from the operator.
- SHA-256, HMAC-SHA-256 and Ed25519 hold.
- Whoever checks has the whole ledger. One row alone shows who signed it, not whether it is still in force.
- Somebody runs the checks. Nothing in this repository schedules `verify_ledger.py` or the comparison with SIGNET's log.
