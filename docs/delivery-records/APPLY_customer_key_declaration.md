# Delivery record: the customer's own key declaration, and probe checks production cannot skip

Branch `gate2-pr2-customer-key-declaration`, from `main` @ `64aeab7` (sentinel_os #199), replayed onto `afbfe0b` (sentinel_os #200). Date: December 13, 2026.

SENTINEL ZERO GAP, Gate 2, second of two pull requests. The first (`APPLY_custodian_checkpoints.md`, sentinel_os #187)
gave each customer its own chain in the custodian's log and kept signed checkpoints of it outside the custodian. Still
open after it:

- N2. The custodian's operator can revoke a customer's key and register one of its own, and the probe compared the
  registered keys only with the one key it was handed (`--sign-key-file`), so a custodian that registered a fake key
  from the start, or a customer's honest rotation, read the same way as each other.
- Every customer-side check in the probe ran only when its input was given, so a run that left the inputs out still
  reported conformant.
- The Gate 2 wording joined a claim the checks prove with one they cannot.

## Owner decisions

Scope approved December 11, 2026: (a) the customer declares its own keys, signed into its own twin, and the probe
compares the custodian's registered keys with that declaration; (b) in a production profile the probe cannot be
skipped; (c) the Gate 2 wording is split into "cannot secretly change the record" and "cannot read". Standing ruling:
enforcing key rules inside the custodian does not work against a hostile operator; check from outside.

Design decisions, one at a time:

1. December 12, 2026, option A. The declaration is signed by a separate **declaration key** the customer keeps offline
   and uses for nothing else, recorded at setup and given to the probe, not by the customer's everyday key. A stolen
   everyday key cannot add a key to the declaration. Note: a lost declaration key means a rotation reads as a finding
   until a new one is set up and given to the probe (a false alarm, never a missed swap).
2. December 12, 2026, option A. A production run is one under the repo's production switch (`FORTRESS_ENV=production`,
   which the image sets since #192) or with `--production`. Every report states its profile; a regulator should accept
   only a report marked production.
3. December 13, 2026, option A. The declaration is the full history: every key ever authorized, with the retired ones
   marked. A key the customer never authorized is a finding, and so is a custodian whose active key the customer retired.
4. December 13, 2026. The owner answered "Go" to the question with option A recommended; this run took that as option
   A. In production the required inputs are the declaration key, the pinned custodian log key and at least one kept
   checkpoint copy; the record of sent nonces stays optional.

## Steps

| Step | What changed |
|---|---|
| 1 | `twin_probe.py`: custody event `customer_key_declaration` (`key_declaration_detail`, `declaration_event_body`, `keep_key_declaration_in_twin`); `assess_key_declaration` counts only a declaration signed by the pinned declaration key for this replica that reads back exactly as written, takes the newest version, lists a repeated or lower version as stale, and makes two different declarations for one version, or none, a finding. `assess_custodian_log(key_declaration=...)` holds every granted registration to the declaration in place of the single-key check: an undeclared key, or a retired key still active, is a finding. New `--declaration-key`. |
| 2 | `twin_probe.py`: `is_production` (`--production` or `FORTRESS_ENV=production`) and `missing_inputs`; every report carries `profile` and `missing_inputs`; in production any missing input makes the probe non-conformant. Outside production the verdict is as before. |
| 3 | `twin_probe.py`: every report carries `claims`: `cannot_secretly_change_the_record` (proven by the report's checks: holds, partly shown, or not shown) and `cannot_read` (trusted by design, detection only, worded for the custody model). |
| 4 | New `scripts/record_key_declaration.py`: signs the declaration with the declaration key and keeps it in the twin; refuses a declaration the probe could not read. |
| 5 | `twin_attestation_spec_v1.md` section 1 (the two claims), new section 7.5, section 9 (usage, report fields, production runs); `DEPLOYMENT.md` row; `COMPLIANCE.md` note; `docs/CHANGELOG.md`; this record; the probe's module docstring. |
| 6 | Fixes for the fresh-context review below: in production a kept checkpoint copy counts only when the check verified it, and two different declarations for one version are a finding wherever they fall in the log. |
| 7 | After sentinel_os #200 moved the delivery records, this branch was replayed onto `main` @ `afbfe0b` (one changelog conflict, both entries kept) and this record moved to `docs/delivery-records/` with a row in its index. |

## Tests

- `Tests/test_customer_key_declaration.py`, 30 tests, no database: an honest customer is clean (1); the operator's key
  swap (2) and a fake first key (3) are findings naming the undeclared key; an honest rotation is clean where the
  single-key check flags it (4); a declaration signed by another key (5), sent again at an older version (5b), signed
  twice for one version (5c, and 5c2 after a newer one), missing (5d) or made for another replica (5e) is handled as section 7.5 says; a retired
  key kept active is a finding and a revoked key is not active (6, 6b); malformed declarations are refused when made;
  production with every input and nothing wrong is conformant (7); production missing the declaration key, the
  custodian log key, every checkpoint copy (8), every copy that verifies (8a) or a custody model (8b) is not, and the production switch turns the
  profile on (8c); outside production the verdict is as before (9); the claims (10 to 10d); the command line.
- `Tests/test_customer_key_declaration_twin.py`, 2 tests through a real twin receiver (PostgreSQL, the shared `setup`
  fixture): the command keeps a declaration that reads back and holds; the operator's key swap is caught even after
  whoever holds the ship token adds a declaration of its own.
- Every new check was broken on purpose, one at a time, and a test failed each time (25 mutations, 25 caught).
- No pre-existing test was edited.

Status at the end of the run: the full suite (`pytest . ../tools`, real PostgreSQL 16 and Redis) 2219 passed, 22
skipped, 0 failed, on step 6; `main`'s CI on `64aeab7` reported 2187 passed, 22 skipped (the 32 new tests account for
the difference). `ruff check .` and `bandit -r . -c bandit.yaml` clean; `tools/doc_freshness.py` FRESH.

## Fresh-context review

Before the pull request, a reviewer that saw only the diff and the plan reported two gaps, both fixed in step 6 with a
test that failed before the fix:

1. High. The production rule "at least one kept checkpoint copy" counted raw entries, and the checkpoint check skips a
   copy naming another chain without a finding; whoever holds the ship token could keep such a copy in the twin and
   make a production run with no verified checkpoint conformant. The rule now counts copies the check verified.
2. Low. Two different declarations signed for one version went unreported when both came after a newer version. Every
   counted declaration is now compared by version before the stale check.

## Rule 3

No ledger column and no ledger record kind was added. The declaration lives only in the customer's twin custody log,
an existing event stream (section 5), so this pull request needed no ruling on the reading of rule 3 that PR 1 used.

## Limits, kept in the wording

- The custodian holds the decryption key and can read every row: "cannot read" is trusted by design, detection only.
- The active key is read from the order of the custodian's log, which is protected only from the first kept
  checkpoint on; a custodian hostile from day one with no copies kept is not caught (high until copies are scheduled).
- In production, "a kept checkpoint copy" means at least one; how old it may be is still set only by
  `--checkpoint-max-age`, which stays optional.
- A production run under model D that is not given `--sign-key-file` opens no envelopes through the custodian; that
  input is outside this scope and stays optional.

## Open, outside this pull request

- Nothing schedules `scripts/record_custodian_checkpoint.py` or prompts the customer to run
  `scripts/record_key_declaration.py` (Gate 7).
- N4 (the CNS pin compares a tag name, not a commit) and the twin's acceptance of unverified outcome-transition
  signatures are unchanged.
