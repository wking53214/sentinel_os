# Review: ledger rows that carry no signature (v1)

Date: 2027-01-01. Read and run against `main` @ `d47911b` and the branch of `docs/delivery-records/APPLY_writer_without_owner_login.md`. **This is a review. It changes no code, no hash and no record.** The findings in section 2 are as they were on that commit. Items 1 and 2 of section 3 have since been built (`docs/delivery-records/APPLY_signed_evidence.md`), and section 4 was wrong about the smallest step and is corrected.

## 1. The question

The ledger signs a row when the row names who wrote it. Some rows name nobody, and others are of a kind that is never signed. The question for each kind is not "is it signed" but "what can someone do with a false one".

**The attacker tested** holds the restricted runtime account's password and nothing else: no signing key, no anchor, no owner login. They can add a row with a correct hash and a correct link. They cannot change or remove one. An attacker who has taken over the writer itself also holds the key, and nothing here stops them: see `OUTSTANDING_SEPARATE_SIGNER_v1.md`.

Each false row was added to a real ledger with enforcement on, then checked with `verify_chain` and with the customer's own verifier (`twin_custody.verify_rows`). EXECUTED unless marked INSPECTED.

## 2. Findings

| Record class | Can it affect a decision or a compliance conclusion? | Current integrity protection | Authentication requirement | Recommended action |
|---|---|---|---|---|
| `observed_event` | **Yes.** A false one is accepted by both checks, and the evidence floor and `reconstruct_decision` read these rows. If it takes the event id of a decision not yet made, the real decision is **refused** by the unique index | Hash and link. Written in the same transaction as its decision, whose signed content lists the event ids | It should be vouched for by the signed decision it belongs to | **Stronger verification.** Report an event that no signed decision lists. No new signature |
| Note of a refused duplicate (`decision_attempt_blocked`) | No code reads it (INSPECTED). A false one misleads a person reading the history | Hash and link | Low | **Leave it.** The signer's growth check (signer design, 4.3) covers it later |
| Row that names no writer, `contract_deletion` | **Yes, and this is the serious one.** One false row turned a retention finding from `overdue` to `deleted_on_time`, and both checks said the chain was sound | Hash and link. Signed only if the caller chose to give a name | **Required.** It is the proof that personal data was deleted | **New attestation rule**: no name, no row, from a marker on |
| Row that names no writer, other kinds: `contract_ingest`, `contract_egress`, `regulatory_disclosure`, `outcome_harm_event`, `recommendation_shadow_run`, `recommendation_shadow_score` | **Likely yes** (INSPECTED, each not attacked): they feed retention, disclosure, harm and shadow reports | As above | **Required** for the contract and disclosure kinds | Same rule, same marker |
| Row that names no writer, of a kind that must name one (`human_selection` and the rest of `ALWAYS_NAMED_KINDS`) | No: a false one is reported `UNATTESTED` | Hash, link and signature | Met | None |
| Row from the older `append()` | Not a decision. A false one passes both checks | Hash and link. That hash form does not cover a name | Low: nothing in this repository or in GSA-815 calls `append()` outside tests (INSPECTED) | **Retire the path**, then report any such row after a cutover marker |
| `attestation_policy`, the row that says signing is enforced | A false one can only make the check stricter: unsigned named rows after it become violations (INSPECTED) | Hash and link | Low | None |
| Cassette binding from before `binding_attestation` | **Yes, in principle.** The first binding decides which content may use a version label, and an old unsigned one still counts | Hash and link. Every signed row after it commits to it through `previous_hash` | Cannot be added now: a signature made today says nothing about then | **Leave them.** Compare with the twin once, and record the result outside the ledger |

Two limits run through the table:

- **A later honest row covers a false one.** The next signed row links to it, and the next anchor seals over it. Being inside a sealed chain proves a row was there at that time, not that it was genuine.
- **Most signed rows are signed by name only.** (Since January 1, 2027 every new row that names somebody is signed with its content: `docs/delivery-records/APPLY_trust_review.md`. Rows from before stay as they are.) Decisions and cassette bindings are signed with their content (`abv3`). Every other signed kind is signed over its name, its kind and its place in the chain (`abv2`). Its content is held by the hash, which the attacker in this review could not change, but whoever holds the database owner's login could rewrite such a row and re-link the rows after it. The anchor and the twin are what catch that, not the signature.

## 3. What to do, in order

1. **Built.** **Contract and disclosure rows must name their writer, and be signed with their content.** A deletion record is a compliance conclusion in itself. This is the same shape as `binding_attestation`: a marker row, rows after it that are unnamed or unsigned are a violation, rows before it are left alone. Checkers are upgraded first. It adds no column and changes no hash.
2. **Built.** **An event with no signed decision behind it is a finding.** It turned out that only some decisions list their events, so the ledger now seals the list into each new one. The check reports the false event. It does not stop the refusal it causes, which would need the unique index to cover decision and event together, a schema change that should be weighed on its own.
3. **Retire `append()`**, which closes the older path and its hash form for new rows.

## 4. What a permission change can do

**More than the first version of this section said.** It missed who holds the login. The twin shipper only reads, and has no signing key, yet it held the account that adds rows: that is the attacker of section 1, exactly. It now has a read-only account, and the same one is for the customer's detector. The runtime account also could choose a new row's number, so a false row could be filed as older than a marker; it no longer can.

Among programs that do write, less. The account that adds decisions is the account that adds everything else, in one table, so a database grant cannot tell a real row from a false one of the same kind. Separate accounts for each kind, held by separate processes, would work, and that is the caller policy in section 4.2 of the signer design, where it can be enforced on content and not only on a login.

## 5. Not done

- The kinds marked "likely yes" were read, not attacked one by one. They have been since: `docs/assurance/ADVERSARIAL_FINDINGS.md`, section 2.
- No production ledger was examined. Whether any holds rows like these is unknown. A query for unnamed rows of the kinds above, compared with the twin, would say.
