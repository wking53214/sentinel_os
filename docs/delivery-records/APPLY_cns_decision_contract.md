# Delivery record: the CNS decision contract, from harness to twin

Branch: claude/sharp-brown-dkitze

Source: the CNS integration campaign (9.1 toward 9.5), baseline `main` @ `7c7e1e4`, CNS pinned at tag `v4.4.0`
= `3c3321710eba7549bd13ee4c7e227399e4021722` (CNS `main` was at `1abee59`; `cns/` is byte-identical between the two,
and the `sentinel_os` entry of `cns_composition/consumers.py` is unchanged).

## What was true before

Every claim below was executed against a live PostgreSQL 16 on the baseline, not read from comments.

- `governance_harness.process()` decided with `safe is True`; `_write_decision` persisted `bool(safe)`. A decider
  answering `"yes"` was reported `governance_blocked: True` and written to the ledger as `approved: True` with CNS
  gate outcome `pass`.
- `append_decision` computed the CNS subject digest over `json.loads(json.dumps(input_data))` and its comment called
  that "exactly as it will be stored". jsonb is not JSON: it stores numbers as `numeric`, so `1e+16` comes back as the
  integer `10000000000000000`, and it refuses text holding U+0000. A decision with `{"balance": 1e16}` was written and
  then reported by `verify_chain` as both a content hash mismatch and TRANSPLANTED: an honest row indistinguishable
  from tampering. Run against CNS's own 38 published digest vectors, exactly two do not survive jsonb
  (`float_exponents` changes digest, `nul_and_control_characters` is refused by the database).
- The writer stamped `output["gate"]` (name, position, outcome) and nothing read it back. With `current_hash`
  recomputed (the attacker the subject binding is built against), a PASS standing over a refusal, a RETRY, an
  outcome outside the CNS vocabulary, an ALPHA position or another cassette's name all verified clean in both the
  primary verifier and the twin.
- A decision row with `subject_digest` stripped read as one written before receipts, so the TRANSPLANTED check
  switched itself off for it.
- `requirements.txt` pins `cns` at a tag and states in a comment that the tag names `3c33217`. The provenance test
  compared only the requested ref, so a moved tag would install different code and pass.
- `sage_k/graph_extractor.py` built `cns.graph.Edge` by position: a field reorder in CNS would have swapped the ends
  of every edge without an error.
- The consumer registry CNS keeps for `sentinel_os` matched this repository's imports exactly
  (`cns_composition.consumers.scan` on the checkout equals `REQUIRED["sentinel_os"]`), but that was checked only on
  the CNS side, and only when a Sentinel checkout sits beside CNS.

## Steps

1. Step 1 (commit 00f7fa0): `governance_harness.py`. `_write_decision` persists `decision.get("safe") is True`, the
   guard `process()` already used.
2. Step 2 (commit 57fdce2): `governance/ledger_postgres.py`. New `jsonb_unfaithful(value)` names the first float of
   magnitude 1e16 or more, or text (key or value) holding U+0000; `append_decision` refuses such input_data before
   any row is written. Storage behaviour is Sentinel's, so the rule lives here, not in CNS: CNS's own domain says a
   number with an exponent is a float, which jsonb does not honour. The CNS vectors are vendored as
   `Tests/fixtures/cns_digest_vectors_v4.4.0.json` (byte copy of `contracts/digest-vectors.json` at `3c33217`, SHA-256
   pinned in the test).
3. Step 3 (commit a4174f5): `canonical_fields.py`, `twin_custody.py`, `governance/ledger_postgres.py`.
   `gate_outcome_of` moves verbatim to `canonical_fields.py` (re-exported from `ledger_postgres` under its old name)
   beside a new `gate_record` builder the writer now stamps with. `twin_custody.verify_gate_record` re-derives the
   record from the row's own output and cassette_version and refuses a gate record without a subject_digest;
   `twin_custody.binding_downgrade` refuses an unbound decision once any decision on the chain has been bound.
   `deep_verify_row`, `verify_rows` (so `tools/verify_receipts.py`) and `PostgreSQLLedger.verify_chain` all call the
   same two functions and report under the existing word TRANSPLANTED.
4. Step 4 (commit 6437168): `requirements.txt` (comment only; the pin is unchanged), `sage_k/graph_extractor.py`
   (`Edge` by keyword), new `Tests/test_cns_contract_compat.py`: installed commit equals the stated commit for the
   pinned tag and the version matches; this repository's CNS imports, scanned with CNS's own `scan`, equal the
   registry in the pinned package, and CNS still provides all of it; the gate vocabulary inside hashed rows; the
   `TypeError` refusals the writer and both verifiers catch; the graph fields sage_k builds.
5. Step 5: `COMPLIANCE.md` Last Updated stamp moved to `main` @ `7c7e1e4` with these changes; this record.

## Pre-existing tests edited (rule 6)

None. `Tests/test_verdict_receipts.py` still imports `gate_outcome_of` from `governance.ledger_postgres`, which
re-exports it.

New: `Tests/test_cns_decision_contract.py` (23 cases) and `Tests/test_cns_contract_compat.py` (19 cases). Run against
the code before each step, the Step 1 cases fail for four truthy answers and the eight Step 3 attack cases all fail
(the attack verified clean); the honest-row and historical-fixture controls pass before and after.

## Not changed

- No ledger column, no hashed-field list, no canonical form. Every row already written hashes and verifies as before;
  the pre-receipts fixture verifies under the new checks. Rows written before Step 1 by a decider that answered a
  truthy non-boolean still read `approved: True`: the raw answer was not stored, so no verifier can tell them apart.
- The CNS pin, and CNS itself. No CNS pull request: nothing found here belongs in the shared contract.
- `cns.gate.GateResult`, `GateChain` and `resolve` were evaluated and not adopted. A Sentinel decision is one verdict
  from one gate (the cassette, at OMEGA); there is no set of verdicts to resolve and no ALPHA gate modelled as a CNS
  gate, so a `GateChain` would be an empty `alpha` and `resolve` a wrapper over one value. Adopting either would also
  change the registry CNS holds for this repository and so need a CNS release and a repin first.
- `gate_outcome_of`'s key order: an output declaring both `approved: True` and `safe: False` still reads as PASS. No
  production writer produces both (the harness writes only `approved`); recorded here, not changed.
- jsonb fidelity of `output`, `policy_parameters` and `ai_cost`: a 1e16 float there still produces a false content
  hash mismatch. Same cause, outside the CNS binding; separate work.
- The violation vocabulary. A gate record that disagrees with its decision, and an unbound decision after binding
  began, are both reported as TRANSPLANTED rather than under a new word.
