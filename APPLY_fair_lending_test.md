# Apply document: standalone fair lending test

Delivered on branch `claude/fair-lending-test-tool` of `wking53214/sentinel_os`,
on top of `main` @ `77225ea` (sentinel_os #157), one commit per numbered step.
This document is the delivery record.

---

## 1. What changed, in plain words

A lender can hand over a spreadsheet of its mortgage decisions (approvals and
denials) and get back a fair lending test report, without the ledger, the twin
or any database. It answers three questions:

1. Do applicants of one race or ethnicity get approved at less than four-fifths
   the rate of the best-treated group? (Needs the applicant's self-reported
   race/ethnicity column.)
2. Do properties in one ZIP code or county get approved at less than
   four-fifths the rate of the best area?
3. Does every denial carry a specific reason, as Regulation B 1002.9 requires?

Why it was needed: the governed path writes a decision to the ledger only when
the decision shows an integrity issue, so approvals leave no row and the ledger
cannot produce an approval-rate test. The existing cohort checks measure loan
performance over three years and need a twin and a scheduled sweep. A state
attorney general's fair lending test of underwriting (the Massachusetts / Earnest
settlement, July 2025, is the model) needs every decision at decision time.

Legal footing: the two approval-rate screens cite the Fair Housing Act
(42 U.S.C. 3605) and state law, with the discriminatory-effects theory as the
Supreme Court recognized it in Inclusive Communities (2015). They do not cite
ECOA / Regulation B, because the CFPB's amendment effective 2026-07-21 states
ECOA does not authorize disparate-impact liability, and they do not cite HUD's
24 CFR 100.500, which HUD has proposed removing. The denial-reason screen still
cites Regulation B 1002.9, which is unchanged. The footing is dated in every
report and says to confirm it with counsel.

The report is a JSON record plus a readable Markdown document drawn from it. It
is sealed with a full SHA-256 digest of its body and, when
`SENTINEL_REPORT_SIGNING_KEY` (or `SENTINEL_REPORT_SIGNING_KEY_FILE`) is set, an
HMAC-SHA256 tag labelled with `key_fingerprint`. There is no default key. The tag
is a shared-key tag, not a public-key signature, and the report says so.

## 2. Files

- `sentinel_os/fair_lending_test.py` (new): loader, three screens, seal,
  verify, Markdown rendering, command line.
- `sentinel_os/Tests/test_fair_lending_test.py` (new): 36 tests, pure logic,
  no database.
- `sample_data/FAIR_LENDING_TEST_DEMO_v1.md` and `.json` (new): the report on
  the 10,000-row synthetic file, unsigned.
- `sample_data/README.md`: one section describing the demo output.
- `sentinel_os/COMPLIANCE.md`: one bullet under Bias & Fairness and one
  sentence after the stamp naming this branch. No other claim changed.

No existing code file changed. No ledger column, hashed field or record kind
was added. The existing checkers in `regulatory_checks.py` and the Reg B lens
profile are imported and called unchanged.

## 3. Steps

1. Export loader and Fair Housing Act footing.
2. The three screens and the report body.
3. Seal, verify and render.
4. Command line, demo output, documentation (this record).

## 4. How to run it

```
cd sentinel_os
python3 fair_lending_test.py LENDER_EXPORT.csv --out-prefix REPORT_v1
python3 fair_lending_test.py --verify REPORT_v1.json
```

Column contract (first name present wins): id `loan_number` / `application_id`
/ `uli`; decision `decision` (approved, originated, denied) or HMDA
`action_taken` codes (1, 2, 8 approve; 3, 7 deny; anything else is skipped
with its reason); `property_zip`; `property_county_fips` / `county_code`;
`adverse_action_reason` (several reasons separated by `;` or `|`);
`applicant_race_ethnicity` (self-reported). An output file that already exists
is never overwritten. `--require-signature` refuses to write an unsigned report.

## 5. Test status

- New tests: 36 passed.
- Full suite (`python -m pytest . ../tools`, native Postgres 16, Redis, twin OS
  identities provisioned as CI does): 1445 passed, 22 skipped, 0 failed.
- `ruff==0.15.22 check .` and `bandit==1.9.4 -r . -c bandit.yaml`: clean.
- No pre-existing test was edited.

## 6. Known limits, stated in every report

- Counteroffers count as approvals; their reasons are not screened.
- Pricing disparities are not tested.
- Model inputs are not screened (an export shows outcomes, not inputs).
- BISG estimates are not computed; only self-reported race/ethnicity is used.
- Everything read is the lender's own statement, stamped attested, not verified.

## 7. Observed on the synthetic file, not changed here

The Reg B reason checker scores a short reason with no generic phrase and no
case value (for example "high DTI" or "credit issues") at 0.5, which passes the
0.5 threshold. On the synthetic file every one of the 3,491 denials passed,
including 406 reasons of three words or fewer ("high DTI" 101, "income
insufficient" 101, "credit issues" 99, "low credit score" 105). The mortgage
cassette's own thin-reason bar (`_THIN_REASON_WORD_COUNT = 3`) would count the
301 two-word ones as integrity issues on the governed path, so the two checks
disagree about the same text. Whether to tighten the Reg B bar is a calibration
decision for that lens and is left to the owner.
