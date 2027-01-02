# Delivery record: labels must be text, and a correction says one thing

Branch: `claude/text-labels-and-corrections`, from `main` @ `d32b9e8`.

Source: an independent review of the CNS decision work (pull requests 202, 203, 205 and 229).

## What was wrong

1. jsonb returns every key as text. Number keys such as `{2, 10}` sort differently as text, so a decision holding
   them was written and then reported as a hash mismatch by both verifiers, for good. Reproduced in
   `input_data`, `policy_parameters`, `output`, `ai_cost`, an observed event and a rule set's parameter metadata.
2. `supersede_decision` accepted `{"approved": "false"}` and contradicting `approved` and `safe`.

## Steps

1. `jsonb_unfaithful` refuses a key that is not a str. Corrections and legacy rows turn keys into text before
   this check, as they did, and are unaffected.
2. `GovernanceHarness` applies the writer's rule to the policy snapshot before binding, so such a rule set is
   refused at start and at swap, and the current one keeps governing.
3. `supersede_decision` runs `declaration_fault`. The verifiers are unchanged.

## Version labels moved, caused by step 2

`governance_harness.py` is on the shared code-hash surface, so step 2 moved every fingerprint. As for earlier
changes to that surface, each label moves: mortgage 1.0.8, ivr 2.0.16, banking 2.0.11, governed action 1.0.2,
Reg B lens 1.0.6, action custody lens 1.0.2, case facts review and stated figures 1.1.1. No rule's behaviour
changed. A deployment binds the new labels at its next start, and earlier rows are untouched.

Not checked: whether the GSA-815 repo has already used ivr 2.0.16 (this run could not read it). Check before merge.

## Pre-existing tests edited, all caused by step 2

Only the version label or recorded code hash changed in each:
`test_cassette_version_labels.py`, `test_stated_figures.py`, `test_case_facts_review.py`,
`test_governance_harness.py`, `test_mortgage_cassette.py`, `test_rl_out_of_kernel.py`.

## Behaviour to know about

- A rule set with number keys that happen to sort the same both ways (`{1, 2}`) worked before and is now refused.
- A regulatory lens whose sealed entry (`output["live_lenses"]`) holds a non-text key cannot be checked at start:
  the entry is made per decision. Such a decision is now refused with `ValueError` when it is written, where it
  was written and then read as tampered. Read from the code, not run with such a lens.

## Not fixed

- Rows already written with number keys still read as tampered. No verifier was loosened.
- A stored decimal changed past about 17 significant digits still verifies.
