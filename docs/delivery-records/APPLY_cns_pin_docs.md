# Delivery record: CNS pin in the documents matches requirements.txt

Branch: claude/cns-pin-doc-reconcile

Source: the 2026-12-03 external review of main @ `77225ea`, item P2 "Reconcile CNS version documentation".

## Steps

1. Step 1 (commit 420bf6d): `README.md` named CNS v4.1.0 in its dependency table and v4.3.0 in the CNS connection
   section and the dependency table further down; `docs/GLOSSARY_v1.md` named v4.1.0. `sentinel_os/requirements.txt`
   pins v4.4.0, and CI installs and passes on v4.4.0. All four statements now name v4.4.0. The 2026-11-10 CNS check
   line keeps its date and commit and now says that check predates the v4.4.0 pin and was not rerun.
2. Step 2 (commit eecf87d): `sentinel_os/Tests/test_cns_pin_docs.py`. Reads the cns pin from requirements.txt and
   fails when a pin statement in README.md or docs/GLOSSARY_v1.md names another release. It matches the phrasings
   those documents use for the pin and nothing else, and it fails if it finds no pin statement at all, so a reworded
   document cannot make it pass by matching nothing.
3. Step 3: this delivery record.

## Pre-existing tests edited

None. One new test.

## Not changed

- `sentinel_os/twin_verification_report_v2.md` names cns v4.0.0. It is a dated record of what that run installed,
  not a pin statement, and stays as written.
- `tools/doc_freshness.py` still covers only `sentinel_os/COMPLIANCE.md`. Widening it to the README was not done:
  the README is not written in its claim-and-stamp form.
- No code, dependency or CNS version changed.

## Verification

- The new test fails on the pre-step-1 documents, reporting README.md lines 28, 37 and 102 and GLOSSARY line 78,
  and passes after step 1.
- Full suite run locally without Postgres, redis-server or root: the set of failing and erroring tests is identical
  on main and on this branch (all environmental); the branch adds one passing test.
- `ruff==0.15.22 check .`: clean. `bandit` on the new file: clean.
