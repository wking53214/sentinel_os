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

No pre-existing test was edited.

## Behaviour to know about

- A rule set with number keys that happen to sort the same both ways (`{1, 2}`) worked before and is now refused.
- A regulatory lens whose sealed entry (`output["live_lenses"]`) holds a non-text key cannot be checked at start:
  the entry is made per decision. Such a decision is now refused with `ValueError` when it is written, where it
  was written and then read as tampered. Read from the code, not run with such a lens.

## Not fixed

- Rows already written with number keys still read as tampered. No verifier was loosened.
- A stored decimal changed past about 17 significant digits still verifies.
