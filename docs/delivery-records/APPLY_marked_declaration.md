# Delivery record: the verifiers hold a marked decision to the writer's declaration rule

Branch: claude/sharp-brown-dkitze

Source: a close-out review of the CNS hardening work. The hardening brief asked for conflicting decision fields
to be tested both before writing and during verification; only writing had been covered. Baseline `main` @
`6d40246`; CNS pinned at `v5.0.0`, unchanged.

## What was true before

`append_decision` refuses an output whose `approved` or `safe` is not an exact bool, or whose two keys disagree,
and only then stamps `decision_reading: cns_gate`. Neither verifier checked it. Executed: a row carrying the
mark with `{"approved": true, "safe": false}`, gate-stamped, digest-bound and rehashed, passed the twin.

## Step

1. `c77d37d`: `twin_custody.verify_gate_record`, which `verify_chain` and the twin both call, runs
   `declaration_fault` on a row carrying the mark and reports TRANSPLANTED.

Tests: five cases added to `sentinel_os/Tests/test_decision_reading.py`. Without the change the four forged rows
fail; the unmarked historical row passes with and without it.

## Historical records

No row is rewritten. Rows without the mark are read as before, including bound rows that hold both keys.

## Not closed by this

- A forger who also removes the mark is read as an older row. Requiring the mark on every decision after the
  first marked one would report honest rows during a rolling upgrade, so it was not added.
- STACK-Kernel's Rust verifier does not yet apply this check. Its comparison job is pinned to an earlier
  `sentinel_os` commit, so it is not affected until that pin moves.

## Pre-existing tests edited (rule 6)

None.
