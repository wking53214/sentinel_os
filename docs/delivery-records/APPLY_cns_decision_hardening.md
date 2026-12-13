# Delivery record: CNS decision hardening, one decision with one meaning end to end

Branch: claude/sharp-brown-dkitze

Source: the CNS integration hardening campaign (9.5 toward 9.7), baseline `main` @ `73ec8d9`, CNS pinned at tag
`v4.4.0` = `3c3321710eba7549bd13ee4c7e227399e4021722`. The pin, `requirements.txt` and CNS itself are unchanged.

## What was true before

Every claim below was executed against a live PostgreSQL 16 on the baseline, not read from comments.

- **Issue A, contradictory decision fields.** `canonical_fields.gate_outcome_of` reads `approved` first, then
  `safe`, by `is True`. The conservation boundary (`conservation/judgment.py`) judged the same output by
  `bool(output["approved"])`. Run through the real `GovernanceJudgmentTransformer`:
  `{"approved": "false"}`, `"yes"` and `1` were terminal_breach to the gate and APPROVED to the boundary;
  `{"safe": True}` was pass to the gate and BLOCKED to the boundary; `{"approved": True, "safe": False}` was
  written as pass from contradictory fields. The writer accepted all of them. The governed lane
  (`governance_harness.py`, the only first-party caller) always writes `approved` as an exact bool, so this was
  reachable through the public `append_decision` API only.
- **Issue B, jsonb fidelity outside input_data.** The writer hashes input_data, policy_parameters, output,
  ai_cost and each observed event body as Python holds them; both verifiers recompute over what jsonb returns.
  Only input_data was checked, and only for floats of 1e16 or more and U+0000. Honest writes that were accepted
  and then reported as tampered by `verify_chain` and the twin: `-0.0` in any of the four fields (jsonb returns
  `0.0`, so the hashed text changes although the CNS digest does not), and `1e16` in output,
  policy_parameters or ai_cost. NaN or a lone surrogate in output surfaced as a raw psycopg2 error at insert.
  The two scalar float columns (`previous_value`, `applied_value`) are `double precision` and returned
  `-0.0`, `1e16` and `1e300` unchanged; `cassette_snapshot` is jsonb but no chain verifier recomputes over it.
- **Issue C, legacy record interpretation.** Binding began at `main` `26d05f9` (2026-10-01). Across all 86
  first-party writer revisions on first-parent history, 28 stamp neither a subject_digest nor a gate record and
  58 stamp both; none stamps one alone. No first-party code before `26d05f9` ever wrote a `gate` output key
  (`git log -S'"gate"'`), but the legacy writer stored a caller's `gate` key like any other. Running the real
  legacy writer (`b864752`) and then today's verifiers on its rows: a row carrying a caller's `gate` key was
  reported `TRANSPLANTED: ... gate record but no subject_digest`. On a mixed chain that false finding hid a real
  attack on a later row. A chain of unbound decisions otherwise verified with nothing saying their verdicts were
  never bound.

## Steps

1. **Step 1, `04e03af`: every hashed jsonb field survives storage.** `governance/ledger_postgres.py`:
   `jsonb_unfaithful` also flags NaN, the infinities and lone surrogates; new `jsonb_stored_form` refuses what
   jsonb would change or refuse, naming the field and path, and stores `-0.0` as `0.0` (equal as a number,
   identical under the CNS encoding, and what jsonb keeps anyway). `append_decision` applies it to all four
   fields and to each observed event body, before the conservation boundary and the hash. The CNS encodability
   check on input_data still runs first, so its refusals read as before.
2. **Step 2, `be134a6`: one output, one decision.** `canonical_fields.declaration_fault` names an output whose
   `approved` or `safe` is not an exact bool, or whose two keys disagree; `append_decision` refuses it before any
   row. `conservation/judgment.py` states the verdict `gate_outcome_of` gives. An output declaring neither key
   still records terminal_breach, as before. `gate_outcome_of` and both verifiers are unchanged, so every row
   already written reads as it was stamped.
3. **Step 3, `125d9bd`: legacy decisions are classified.** `twin_custody.verify_gate_record` refuses a row with
   no subject_digest only when its gate entry is the writer's own stamp, which is what stripping a digest from a
   bound row leaves. `twin_custody.unbound_decisions` names decisions with no subject_digest, under the name
   stack-sentinel reports for the same rows (`decision_rows_without_subject_digest`). `verify_chain` returns
   them as `unbound_decisions`, present only when there are any. `tools/verify_receipts.py` prints them on a
   second line after `VERIFIED`. That line does not start with `  also: `, so the STACK-Kernel crosscheck, which
   reads the first word, the `row=` token and the presence of an `  also: ` line, reads it unchanged.
4. **Step 4: documents.** This record, the `COMPLIANCE.md` stamp, and one sentence in `AUDIT_PLAYBOOK.md` 7.10
   on the new second line.

All new tests are in `sentinel_os/Tests/test_cns_decision_hardening.py` (85 cases, PostgreSQL-backed where the
behaviour depends on PostgreSQL). Run against the code before each step: Step 1's tests 31 of 35 fail, Step 2's
29 of 43 fail, Step 3's first six 4 of 6 fail (the seventh calls a function Step 3 adds). The ones that pass on the old code are deliberate no-weakening checks
(values the old guard already refused, a tampered legacy row, the writer's own stamp without a digest).

## Historical records

No row is rewritten and no hash form changes. Rows written before binding verify exactly as before, now with an
explicit classification. Rows written after binding verify exactly as before: the writer's new refusals are not
applied to rows already written, and `gate_outcome_of` keeps its historical precedence (`approved` first) for
re-derivation. Stripping every binding from the first bound decision onward is still caught only by the head
anchor and row signatures, as before. Stripping a digest and also rewriting the gate entry is no stronger than
stripping both, which was already in that class.

## Pre-existing tests edited (rule 6)

None. Two pre-existing tests shaped the implementation instead: `test_verdict_receipts.py::test_h_nan_input_is_refused_before_any_row_is_written`
(the CNS refusal message for NaN in input_data, so the CNS check still runs first) and
`test_empty_ledger_anchor.py` (the exact empty-chain result, so `unbound_decisions` is present only when
non-empty).

## Not changed

- The CNS pin, CNS, and the consumer registry entry for `sentinel_os`.
- The governed lane (`governance_harness.py`).
- `governance/strictness_floor.py`, which still treats only `approved is False` as a refusal with no mode. A
  `{"safe": False}`-only row is therefore not exempt there. Changing it would reinterpret historical floor
  reports, so it is recorded here as a known limitation.
- `cassette_snapshot` and the varchar columns (`model_identity`, `authorized_by` and others): not jsonb-hashed
  fields recomputed by a chain verifier, so outside Issue B.
