# Regulatory Audit Playbook: What Sentinel OS's Ledger Can and Cannot Prove

**For:** EU AI Act, NAIC, TCPA auditors
**Required:** PostgreSQL read access to the ledger database. Section 2's repro steps need a disposable staging copy — never production.

## Executive Summary

> **Read this first (2027-01-01).** Parts of this playbook describe an earlier system. Where they differ, this box is right.
>
> | This playbook says | Today |
> |---|---|
> | Section 2 and 6, H3: a full rewrite verifies clean | Not any more, for whoever lacks the signing key. Named rows carry a signature, the head is sealed in an anchor file, and a customer twin holds its own copy. **Still true for somebody who holds both the database owner's login and the signing key**, unless a twin or SIGNET's log is compared |
> | H2: nothing binds a cassette version to its content | Bound on the chain (`cassette_binding`, signed) and refused on a mismatch |
> | H4: a changed `cassette_snapshot` passes `verify_chain()` | Still true. Run `validate_cassette_snapshot_chain()` |
> | H5: a wipe verifies clean | Only without the anchor file |
> | H7: the governor's prompt has no separation | It has. See `COMPLIANCE.md` |
> | H8: the worker's own login can switch the triggers off | No. The worker holds a login that can only read and add |
> | Section 4: Phase 2 is not built | The twin, the custodian, receipts and bound versions are. An outside timestamp authority is not |
>
> The findings of the January 2027 review, and what is still open, are in
> [`docs/assurance/`](../docs/assurance/).

This playbook describes what Sentinel OS's ledger can and cannot prove today, and how to check it. It is not a claim that the ledger is tamper-proof.

Sentinel is currently Phase 1: the governance ledger is a self-contained PostgreSQL table, verified by code that runs inside the same trust boundary it's verifying. Every check in this document — including `verify_chain()` — is generated, stored, and evaluated by the same operator a regulator would be investigating. That's an architectural choice, not an oversight, and this playbook is the honest audit path given that choice, not the bulletproof one.

In practice: `verify_chain()` reliably catches accidental corruption and naive in-place edits. It does not, and cannot, prove that an operator with database access hasn't rewritten history — an operator with that access can regenerate a chain that is internally consistent by construction. Section 2 shows exactly how, with runnable SQL, so this isn't a claim to take on faith.

Phase 2 ("Witness") closes this by moving proof outside the operator's control: an external timestamp authority anchors the chain head, and counterparties hold their own signed receipt of each decision at the time it's made. That work is scoped, not yet built (Section 4). Until it ships, the honest claim is: internally consistent, operator-attestable, not independently verifiable. Sections 3 and 5 cover what you actually can check today, and what to ask instead of trusting a single boolean.

### Before You Start

```bash
psql -h <ledger_host> -U <ledger_user> -d <ledger_db>
\dt   -- one relevant table: ledger_entries
```

**Scope of the ledger.** The ledger holds the decisions an auditor is meant to check: every governed decision, approved or blocked, plus the records that govern them. Episodes below the cassette's `governance_trigger` are not governed and leave no row, so row counts here are not a count of all calls, with one exception: while the watch-only precedent lens is inserted, every decision it screens is recorded, and a below-trigger one carries `decision_output->>'governed' = 'false'` (no governor consulted). This is intentional. Open question: whether anyone will need the whole population (for example fairness review across all decisions, or outcome tracking of below-trigger cases, which a recorded below-trigger decision now has); if so, the ordinary cases would need to be counted somewhere, inside or outside the ledger.

Everything in this playbook queries `ledger_entries`. There's no separate table for cassette snapshots, decision records, or anything else — one table, described in full in Section 1.

## 1. What `verify_chain()` Actually Verifies

`verify_chain()` reads every row of `ledger_entries` in `id` order and does the rest in Python. `scripts/verify_ledger.py` runs it. `tools/verify_receipts.py` checks the chain, the signatures and the anchor offline, from an export, and names the same row. Two things it leaves out: the floors (`tools/verify_precedent.py` has those), and a row under a retired key, which it accepts if you list that key's fingerprint as trusted. To write your own checker, use `docs/ledger_format_v1.md`.

For every row it checks, before anything else, two things:

1. **Chain linkage** — this row's `previous_hash` equals the prior row's `current_hash` (the first row's `previous_hash` must be the literal string `"genesis"`).
2. **Content integrity** — it rebuilds a canonical JSON object from the row's own columns and recomputes `sha256(json.dumps(canonical, sort_keys=True))`, in Python's default form: a space after each colon and comma, and every character outside ASCII written as `\uXXXX`. A mismatch against the stored `current_hash` is flagged as a violation.

For a `governance_decision` row the canonical object holds `record_kind`, `action_type`, `node`, `cassette_version`, `input_data`, `policy_parameters`, `reason` (as `reasoning`), `decision_output` (as `output`), `previous_value`, `applied_value`, a derived `parameter_changed` flag and `previous_hash`. Then, each **only when it has a value**: `cassette_hash`, `cassette_code_hash`, `model_identity`, `authorized_by`, `supersedes_hash`, `outcome_obligation`, `replaces_hash`, `ai_cost`, `shadow_run_hash`, `decision_hash`, `authorized_by_sig`, `subject_digest` and `shuffle_seed`. Leave one out and your hash will not match. Every other record kind has its own list: `canonical_form` in `twin_custody.py` is the one place all of them are written down, and `OPTIONAL_HASHED_FIELDS` in `canonical_fields.py` is the list just given.

It then checks the signature on each named row, the digest that ties a decision to its input, the order in which signing of each kind began, and the head anchor. An optional column that is filled on a kind whose hash does not cover it is a violation.

It does **not** cover `id`, `timestamp`, `call_sid`, `cassette_snapshot`, or **any column, or key in `data`, that the record kind does not hash**. On a human review, for example, the `reason` and `action_type` columns are for display: the person's words are in `data`. `docs/ledger_format_v1.md` lists what each kind hashes. Those can change without the hash changing, because they were never part of what got hashed. `id` and `timestamp` aren't semantically part of "what was decided"; `cassette_snapshot` and `call_sid` were added to the schema after the hash format was fixed. But it means "`verify_chain()` says `ok=True`" is a claim about the fields listed above — not about every column in the row. Sections 2 and 3 both depend on that distinction.

Within that scope, `verify_chain()` does what it claims: it catches a bit-flip, a truncated write, or someone editing `decision_output` through a database client without recomputing the hash. What it assumes is that whoever has database access hasn't disabled the protections built to stop exactly that — which is Section 2.

## 2. What It Doesn't Verify: One Precondition, Three Consequences

H3, H4, and H5 are usually described as three separate findings. They aren't independent — they share one precondition, and everything below follows from it.

### The precondition

`ledger_entries` is owned by the application's database role (`iceberg` by default). Table owners in PostgreSQL can alter their own tables regardless of what's been granted to anyone else, including disabling triggers:

```sql
ALTER TABLE ledger_entries DISABLE TRIGGER USER;
```

One statement disables all three protective triggers from `ledger_immutability.sql` at once (`prevent_ledger_update`, `prevent_ledger_delete`, `prevent_ledger_truncate`). No superuser privilege required, just ownership. The deployment ships a separate, restricted `ledger_reader` role (SELECT + INSERT only, no ALTER) specifically to avoid this, and the application refuses to start unless `ICEBERG_LEDGER_RUNTIME_USER` names such a role. The owner login is for `scripts/bootstrap_ledger.py`; with `FORTRESS_ENV=production` the ledger refuses to open in a process that holds it. Whoever does hold it can run the statement above.

**Run everything below against a disposable copy of the schema. Never against a production ledger.**

### H3 — a full, internally-consistent rewrite verifies clean

With triggers disabled, forge a row's content, then recompute that row's hash and re-chain every row after it using the same canonical construction Section 1 describes:

```sql
-- after ALTER TABLE ... DISABLE TRIGGER USER
UPDATE ledger_entries
SET decision_output = decision_output || '{"approved": true, "reasoning": "REWRITTEN: this call was never rejected"}'::jsonb
WHERE id = 3;
-- current_hash for id=3, and previous_hash/current_hash for every row after it,
-- must then be recomputed using Section 1's canonical form — this step requires
-- running the same Python construction verify_chain() uses, not raw SQL
```

Live result: `verify_chain()` returns `ok=True`, zero violations, on a ledger where a rejection was rewritten into an approval. This is the core limit of a self-anchored chain: the party who could tamper with it is the same party whose code defines what "valid" means. A mathematically consistent chain isn't evidence of who wrote it.

### H4 — `cassette_snapshot` isn't part of what gets hashed

Section 1 already establishes this: `cassette_snapshot` is a real column, but never enters the canonical object `verify_chain()` hashes. With triggers disabled the same way, an operator can overwrite it — swapping in a different governance policy than the one that actually ran — and `verify_chain()` reports zero violations, because it never looked at that column.

```sql
-- after ALTER TABLE ... DISABLE TRIGGER USER
UPDATE ledger_entries
SET cassette_snapshot = '<a different policy version>'::jsonb
WHERE id = 3;
```

The check that *does* catch this is `validate_cassette_snapshot_chain()` — a separate function, a separate query, run separately. It reconstructs each decision's cassette from its stored snapshot and hash and flags the mismatch. The gap isn't that no check exists; it's that the previous version of this playbook never told anyone to run it. Fixed in Section 3.

### H5 — a full wipe verifies clean because there's nothing left to check

```sql
-- after ALTER TABLE ... DISABLE TRIGGER USER
DELETE FROM ledger_entries;
```

`verify_chain()` on an empty table returns `ok=True, entries=0` — technically correct, since there are no rows to violate anything. Nothing in the schema records that the table was ever populated. A wiped ledger and one that legitimately never received traffic look identical to this check.

With a head anchor configured (`ICEBERG_LEDGER_ANCHOR_PATH`) and its file present, this no longer holds: an empty table under an anchor that sealed rows is reported as `Chain: TRUNCATED (...)` and `ok=False`, as `tools/verify_receipts.py` reports an empty export. Without an anchor, or with the anchor file deleted along with the rows, the paragraph above still describes what `verify_chain()` returns.

### A fourth thing worth naming here

`timestamp` and `call_sid` aren't in the canonical object either (Section 1). A row's recorded time or Twilio call SID can be altered, with triggers disabled the same way, without invalidating that row's `current_hash`. This matters directly for Section 3's timing check below — it isn't something `verify_chain()` would catch.

## 3. Meaningful Spot-Checks

None of these prove tamper-evidence. They tell you whether the ledger looks plausible — consistent with normal operation — which is a real, useful, different thing.

**Row-count continuity.** `id` is a Postgres `SERIAL` sequence: monotonic, never reused. A gap indicates a missing row.

```sql
SELECT count(*) AS total_rows, min(id) AS min_id, max(id) AS max_id,
       (max(id) - min(id) + 1) - count(*) AS missing_rows
FROM ledger_entries;
```

A gap isn't proof by itself — a rolled-back transaction consumes a sequence value it never uses, so isolated single-row gaps can be entirely benign; treat `missing_rows > 0` as a reason to ask, not a verdict. And this returns `NULL` for every derived column on an empty table, not a reassuring `0` — if you're checking for a wipe, read `total_rows` directly.

**Decision volume over time.** No `decision_date` column — use `timestamp`:

```sql
SELECT date_trunc('day', timestamp) AS day, count(*)
FROM ledger_entries
WHERE record_kind = 'governance_decision'
GROUP BY 1 ORDER BY 1;
```

With the watch-only precedent lens switched on, every decision it screens is recorded, including those below the governance trigger; those carry `decision_output->>'governed' = 'false'` and no governor reasoning, and each opens the cassette's outcome obligation like a governed decision. Add `AND decision_output->>'governed' IS DISTINCT FROM 'false'` to count governed decisions only, and expect the daily count to rise on the day the lens is switched on.

Watch for days that drop to near-zero against an otherwise steady baseline — a partial-wipe indicator, though also consistent with an outage; corroborate against call volume from the Twilio side before concluding either way.

**Field completeness, 20-row sample.**

```sql
SELECT id, input_data, policy_parameters, decision_output, cassette_version, reason
FROM ledger_entries
WHERE record_kind = 'governance_decision'
ORDER BY random() LIMIT 20;
```

Confirm none of those fields are null.

**Reasoning quality, 20 adverse decisions.**

```sql
SELECT id, reason, decision_output
FROM ledger_entries
WHERE record_kind = 'governance_decision'
  AND (decision_output->>'approved')::boolean = false
ORDER BY random() LIMIT 20;
```

A real governance decision cites the actual friction/policy trigger in `reason`; a generic or templated string across many rows is worth escalating.

**Timing plausibility.** Sample decisions roughly six months apart and cross-check `timestamp` against an out-of-band record — Twilio call logs, a CRM entry, anything Sentinel doesn't control. This is not a chain-integrity check: `timestamp` isn't in the canonical hash (Section 2), so `verify_chain()` would report `ok=True` whether or not a timestamp had been altered. The only way to catch a retroactive change is corroboration against a system Sentinel doesn't write to.

## 4. The Architectural Gap & Phase 2 Path

Every gap above reduces to one structural fact: the system is its own witness. The chain verifies itself, the cassette declares its own version, and the hash covers what the cassette says about its parameters, not what its code does. Every proof in Phase 1 is generated, stored, and checked by the same party a regulator would be auditing.

Phase 2 ("Witness") is scoped to externalize that:

- **External chain-head anchoring** (RFC 3161 timestamp authority / transparency log) — fixes H3 and H5. An operator can still rewrite their own table, but can't make the rewrite match an external signature that already committed to the old head.
- **Per-decision counterparty receipts** — the recipient gets a signed copy at decision time. History can't be rewritten unilaterally once someone else holds proof of the original. Fixes H3.
- **Content-addressed cassettes** — identity becomes a hash of full content, including code, loaded by hash rather than name. Fixes H2 and the related gap that the current hash covers parameters, not decision logic.
- **`cassette_snapshot` folded into the chain's canonical form** — becomes part of what `verify_chain()` actually hashes. Fixes H4.
- **Model identity recorded per decision** — every decision carries which model was requested and which model actually served it.
- **Schema-constrained governor input** — validated against a strict schema before assembly, closing the current f-string interpolation path.

This isn't blocking Phase 1's deployment, and Phase 1's core gate — reject-unless-approved — holds independently of any of this (verified live, not asserted). It's scoped for Phase 2. Until it ships, the honest posture is Section 5.

## 5. Auditor Q&A Checklist

Questions to ask, not queries to run — Sections 1–3 cover what's directly checkable.

- **Does the production application connect as the schema-owning role, or as the restricted `ledger_reader` role?** This is the real version of "can someone disable the triggers": owners can always run `ALTER TABLE ... DISABLE TRIGGER`, so the question isn't whether that's possible, it's whether the running app has that access. Check that `ICEBERG_LEDGER_RUNTIME_USER` is set to `ledger_reader` in production, that the worker's environment holds no `POSTGRES_PASSWORD`, and who can read the owner password and the bootstrap's records.
- **Who else has direct database access, and is it logged?** Expect a documented, minimal list, logged separately from the ledger itself.
- **How are backups encrypted, and who holds the key?** Expect encryption at rest, key custody separate from whoever administers the database.
- **What's the incident response if a wipe or rewrite is discovered?** No watermark or external record currently surfaces one on its own — expect a manual/procedural answer today.
- **When does Phase 2 external anchoring ship?** Get a date or an honest "not yet scheduled."
- **How would you rate this system's trustworthiness today, for a consequential decision, in one sentence?** The answer should sound like Section 4, not the pre-rewrite `COMPLIANCE.md`.

## 6. Reference: Current Audit Findings

| Finding | What it shows | Status |
|---|---|---|
| H2 | `cassette_version` is a self-asserted string; nothing binds it to the policy content that ran | Confirmed, live |
| H3 | Full chain rewrite, re-hashed, verifies clean | Confirmed, live |
| H4 | `cassette_snapshot` forgery passes `verify_chain()`, caught only by `validate_cassette_snapshot_chain()` | Confirmed, live |
| H5 | Full ledger wipe verifies clean, `entries=0` | Confirmed, live |
| H7 | Governor prompt assembly has no delimiter/role separation against injected caller data | Confirmed, live |
| H8 | Trigger bypass needs only the app's own credential; runtime-user restriction isn't on by default | Confirmed, live |

H1 and H6 are referenced in this project's finding numbering but aren't in any material available for this playbook — no invented descriptions here. If they're real and just undocumented, point at the source and they'll get folded in with the same rigor as the rest of this table.

The full engine audit (F-A through F-I) and the Phase 2 Witness roadmap referenced in Section 4 aren't checked into this repository as of this writing — no path to link. Treat Section 4 as the current authoritative summary until they are.

## 7. Additional Verification Checks

These check separate claims, not tamper-evidence, which Sections 1 to 3 cover in full. The queries in 7.1 to 7.6 were re-run on 2026-11-10 against rows written by a real `GovernanceHarness` (mortgage cassette, stub decider) on PostgreSQL 16. What a harness row holds: columns `record_kind`, `node` (the cassette's domain), `reason` (the governor's reasoning text), `cassette_version`, `cassette_hash`, and the JSON columns `input_data` (`episode_id`, `issue_count`, `governance_trigger`), `decision_output` (`approved`, the CNS `gate`, and `reasoning_integrity` when present) and `policy_parameters` (a `parameters` map). Earlier revisions of this section queried IVR-era fields (`intent_*`, `risk_level`, `parse_failed`, `long_wait_threshold`) that the current kernel does not write; those queries were removed.

**7.1 Fail-Closed Governor**: an unusable governor answer resolves to `approved: false`.
```sql
SELECT id, (decision_output->>'approved')::boolean AS approved, reason, timestamp
FROM ledger_entries
WHERE record_kind = 'governance_decision'
  AND reason LIKE 'decider_error:%'
ORDER BY id DESC LIMIT 100;
```
Pass: every row `approved=false`. This only finds the failures the harness itself labels `decider_error:`. The governor client fails closed on its own malformed answers too, and those carry its own reasoning text, so this query is a spot check and the tests in `Tests/test_governance_harness_stress.py` are the real evidence.

**7.2 Decision Inputs and Reasoning Persistence**: every decision records what triggered it and why.
```sql
SELECT id, input_data->>'episode_id' AS episode_id,
       (input_data->>'issue_count')::int AS issue_count,
       (input_data->>'governance_trigger')::int AS governance_trigger,
       reason, timestamp
FROM ledger_entries
WHERE record_kind = 'governance_decision'
ORDER BY id DESC LIMIT 10;
```
Pass (for rows written by `GovernanceHarness`; rows written directly to the ledger by other callers have their own `input_data` shape and will show nulls here): `episode_id`, `issue_count` and `governance_trigger` non-null, `reason` non-empty, and `issue_count >= governance_trigger` (a decision is only governed when the issue count reaches the trigger). The exception is a row with `decision_output->>'governed' = 'false'`, recorded below the trigger while the watch-only precedent lens is inserted: it has `issue_count < governance_trigger` and its `reason` says no governor was consulted; leave it out of this check with `AND decision_output->>'governed' IS DISTINCT FROM 'false'`.

**7.3 Cassette Governance**: every decision governed by a recorded cassette version.
```sql
SELECT id, cassette_version, cassette_hash,
       policy_parameters->'parameters'->'governance_trigger'->>'value' AS governance_trigger,
       timestamp
FROM ledger_entries
WHERE record_kind = 'governance_decision'
ORDER BY id DESC LIMIT 10;
```
Pass: `cassette_version` and `cassette_hash` present, parameters non-null. Caveat this check can't resolve: `cassette_version` is self-asserted (H2): nothing here binds the label to the parameters that actually governed the decision. This confirms a version was recorded, not that it was honest.

**7.4 Error Handling**: no approved decision also carries an error reason.
```sql
SELECT id, reason, timestamp
FROM ledger_entries
WHERE record_kind = 'governance_decision'
  AND (decision_output->>'approved')::boolean = true
  AND reason LIKE 'decider_error:%'
ORDER BY id DESC LIMIT 100;
```
Pass: zero rows.

**7.5 Approval Rates (a plausibility check, not a bias test)**
```sql
SELECT node, cassette_version, count(*) AS total,
       round(100.0 * sum(CASE WHEN (decision_output->>'approved')::boolean THEN 1 ELSE 0 END) / count(*), 2) AS approval_rate_pct
FROM ledger_entries
WHERE record_kind = 'governance_decision' AND timestamp > now() - interval '30 days'
  AND decision_output->>'governed' IS DISTINCT FROM 'false'
GROUP BY 1, 2 ORDER BY 1, 2;
```
The `governed` filter leaves out decisions recorded below the trigger without a governor (watch-only precedent lens), which are sealed `approved` true; without it the rate is not the governor's. Pass: rates match what the deployment expects, and a change after a cassette version change is explained. Ledger rows carry no applicant or customer group, so this cannot show disparate outcomes between groups. Group-level fairness screening is the regulatory lens (`regulatory_checks.py`, the four-fifths screen) fed by `obligation_sweep.py`, which a deployer must schedule.

**7.6 Decision Traceability**
```sql
SELECT id, node, input_data->>'episode_id' AS episode_id,
       cassette_version, cassette_hash,
       (decision_output->>'approved')::boolean AS approved,
       reason AS governor_reasoning, timestamp
FROM ledger_entries
WHERE id = <decision_id>;  -- substitute an actual ID from an earlier query
```
Pass: every field populated for a sampled ID.

**7.7 Monitoring & Alerting**: not a ledger query, and there is no metrics endpoint to ask. This repository emits none (`COMPLIANCE.md`). Ask the operator to show, from the worker's JSON logs: failed and dead-lettered jobs, circuit breakers that opened, and every line that starts with `SECURITY:`. Such a line means the ledger left out a row it did not write. Ask who is told when one appears, and when `scripts/verify_ledger.py` last ran and what it printed. Pass: each has a person and a date.

**7.8 Audit Trail Retention**
```sql
SELECT min(timestamp) AS oldest, max(timestamp) AS newest, count(*) AS total
FROM ledger_entries
WHERE action_type = 'governance_decision';
```
Pass: span matches expected deployment history. What this can't rule out: H5. A wiped-and-restarted ledger can look either legitimately young or suspiciously recent depending on what survived: this query alone can't distinguish the two. Cross-check against an external record of go-live date.

**7.9 Lens Floor**: screening by a regulatory lens does not stop without a record.

A governed decision judged through a lens deck names the lenses that screened it in its hashed `decision_output`, under `live_lenses`. `verify_chain()` returns a list `unscreened`: each decision written without a lens that had been screening that node's decisions, with no `regulatory_cassette_removed` row (which names who removed it) in between. That is what a worker restarted without its lens writes.
```bash
python3 scripts/verify_ledger.py        # unscreened rows print with a "?" prefix
```
```sql
SELECT id, authorized_by, data->>'level' AS level, data->>'set_at' AS set_at
FROM ledger_entries
WHERE record_kind = 'floor_policy' AND data->>'floor' = 'lens'
ORDER BY id;
```
Pass: no unscreened rows, or each one explained by the operator. Read the second query before judging: by default an unscreened row is reported and does not fail `verify_chain()`. It becomes a violation only for rows written after a `floor_policy` row at level `enforced`, and stops being one after a later row at level `report`. Both name who decided. An empty result means the floor has never been enforced on this ledger, so `ok: true` says nothing about screening. What this can't rule out: decisions written before the first screened decision for a node, and rows from before this field existed, name no lens and are not reported.

**7.10 Binding Precedent Replay**: applies only where a Binding Precedent lens was inserted.

The lens records, in each decision's `live_lenses` entry, how the decision stands against earlier decisions under the same declared factor list. The offline tool re-runs that rule over an export and compares, with no database.
```bash
python3 scripts/export_ledger.py --out ledger.json
python3 tools/verify_receipts.py --export ledger.json --anchor ledger.anchor \
    --trusted-fingerprints <fingerprints> --key-file keys.txt
python3 tools/verify_precedent.py --export ledger.json --lens lens.json
```
Pass: `VERIFIED` from the first tool and `CONSISTENT` from the second. A second line from the first tool naming `decision_rows_without_subject_digest` lists decisions written before verdicts were bound to their input: their rows verify, but their verdicts were never bound, so they are not evidence of what each decision judged. A line naming `rows_after_last_anchor_unkeyed` lists rows written after the anchor you were given was sealed: they verify against the unkeyed chain only, so ask for a fresher anchor before relying on them. `lens.json` is the lens as declared (name, version, profile, regulation, authority); obtain it from the party that declared it, not from the operator, because the tool checks it against the content hash the ledger recorded at insertion. Add `--statement` and `--signer-pub` to check an Equal Footing Statement a person was given. What this can't rule out: the banded facts in each row are the operator's record of the case. The replay shows the bar was applied evenly to what was recorded, not that what was recorded is true.

## 8. Audit Checklist & Findings Template

| # | Check | Section | Notes |
|---|---|---|---|
| 1 | Chain internal consistency | 1 | Confirms hashes match content within the scope Section 1 defines |
| 2 | Full-rewrite resistance | 2 (H3) | Holds against whoever lacks the signing key. Against the holder of both it and the owner login, only a twin or SIGNET's log shows it |
| 3 | Cassette-snapshot forgery resistance | 2 (H4) | Does not pass — run `validate_cassette_snapshot_chain()`, not just `verify_chain()` |
| 4 | Wipe detection | 2 (H5) | Passes with the head anchor file in place. Ask for a copy of an earlier one and compare |
| 5 | Row-count continuity | 3 | Plausibility signal, not proof |
| 6 | Fail-closed governor | 7.1 | Independently verified live |
| 7 | Decision input and reasoning persistence | 7.2 | |
| 8 | Cassette version presence | 7.3 | Presence only — see H2 caveat |
| 9 | Error handling | 7.4 | |
| 10 | Approval-rate plausibility | 7.5 | Not a bias test, see 7.5 |
| 11 | Decision traceability | 7.6 | |
| 12 | Monitoring active | 7.7 | |
| 13 | Audit retention | 7.8 | See H5 caveat |
| 14 | Lens floor | 7.9 | Check whether the floor is enforced before reading `ok` |
| 15 | Binding Precedent replay | 7.10 | Only where that lens was inserted |

Fill in your own results — this is a template, not a pre-graded scorecard.

## 9. Post-Audit

There's no single number this document can hand you. Checks 1 and 5 to 13 passing tells you the system is behaving as designed and hasn't suffered accidental corruption. Check 2 depends on who holds the signing key and the owner login: ask for both names. If it is one person or one machine, the accurate claim is *internally consistent and attested by its operator*. It becomes *checkable without trusting the operator* only for the rows a customer's twin received, or for the period in which somebody independent compared SIGNET's log with the ledger. No signature shows that what was recorded is true.

If checks 1 or 6–13 fail: that's a real defect, not an architectural limit — file it as an incident with Sentinel, not a footnote in your report.

Checks 14 and 15 are of the same kind as 6 to 13: a failure is a defect or an unrecorded act, not an architectural limit.

## Contact & Support

- Questions and findings: see [`SECURITY.md`](../SECURITY.md) at the repository root. There is no support desk.
- **Code:** github.com/wking53214/sentinel_os

All compliance documentation is version-controlled in the repo root.
