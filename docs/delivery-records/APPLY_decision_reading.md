# Delivery record: the strictness floor reads a decision the way its CNS gate does

Branch: claude/sharp-brown-dkitze

Source: the limitation left by `APPLY_cns_decision_hardening.md`, with the user's choice of option (a): apply the
gate's reading to new rows only. Baseline `main` @ `280a29f`; CNS pinned at `v4.4.0` = `3c33217`, unchanged.

## What was true before

`governance/strictness_floor.py` counted a decision as a refusal (which says nothing about the mode) only when
`output["approved"] is False`. Every other decision naming no mode, on a node held to a mode, was reported
DOWNGRADED as an approval naming no mode. A decision refusing under `safe` alone, or declaring neither key, has a
CNS gate record of `terminal_breach`, so the floor read it one way and the gate another. The governed lane writes
`approved` as an exact bool, so every row it has written reads the same both ways; the difference is reachable
through the public `append_decision` API. No stored row says whether it was written before or after the writer
began refusing ambiguous declarations, so a reader could not apply the gate's reading to new rows only.

## Steps

1. **Step 1, `d3cacf0`: mark new decisions.** `append_decision` stamps `output["decision_reading"] =
   "cns_gate"` (constants `DECISION_READING_KEY`, `DECISION_READING_GATE` in `canonical_fields.py`) beside the gate
   record, inside the hashed output mapping (rule 3: an existing hashed slot, no new column), and refuses a
   caller-supplied entry. The verifiers need no change: the mark is hashed like the rest of the output and
   `gate_outcome_of` does not read it.
2. **Step 2, `d781b1a`: the floor reads marked decisions by their gate.** `strictness_floor.refused` reads a
   marked decision by `gate_outcome_of` (anything but PASS is a refusal) and every other row by the old rule. The
   primary verifier (`verify_chain`) and the witness (`witness_checks.floor_findings`) both call
   `strictness_floor_findings`, so both change together.
3. **Step 3: documents.** This record and the `COMPLIANCE.md` stamp.

Tests: `sentinel_os/Tests/test_decision_reading.py`, 15 cases. Without Step 1's code all 6 Step 1 cases fail;
with the old floor 3 of the 9 Step 2 cases fail, exactly the three readings this change moves (`{"safe": False}`
marked, an output declaring neither key marked, and the live chain where the primary verifier and the witness
must agree). The other six pass either way, by design: they pin the readings that do not change.

## Historical records

No row is rewritten and no hash form changes. Every row written before Step 1 carries no mark and is read by the
floor exactly as before, so no report already given about it changes. A mark with any other value is read as an
older row. A rehashing attacker who adds the mark to an older refusal gains nothing that setting
`approved: false` did not already give.

## Pre-existing tests edited (rule 6)

None.

## Not changed

- The CNS pin, CNS, the verifiers, `gate_outcome_of` and its `approved`-first precedence for older rows.
- The governed lane: every decision it writes reads the same under the old and new rule.
