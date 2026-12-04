# Fair lending test report

Generated 2026-12-04T13:06:19+00:00 | report version 1

**UNSIGNED.** Body SHA-256 `4a7b678977467eec2502d1426ea2c62625d90b8f59dda2f5932c4bab367cee07`. The digest catches accidental change only.

## Input

- File: `mortgage_cassette_synthetic_customers_v2.csv`
- File SHA-256: `2627614fa2559da134358daf32d30dc40140588bfc695dcee982edb80aad9d03`
- Rows read: 10000; used: 10000 (6509 approvals, 3491 denials); skipped: 0

## Result

**Overall: FLAG: needs human review**

- approval rate by group: NOT EVALUATED
- approval rate by geography: FLAG: needs human review
- denial reason specificity: PASS: nothing flagged (not a certification)

## 1. Approval rate by applicant race/ethnicity

Status: **NOT EVALUATED**

- Why: the export carries no applicant race/ethnicity values (column applicant_race_ethnicity absent or empty)
- What would close it: add the applicant's self-reported race and ethnicity, as collected for HMDA, as an applicant_race_ethnicity column and run the test again

## 2. Approval rate by property location

Status: **FLAG: needs human review**

Provenance: attested (property location as supplied in the lender's export).

| Level | Status | Areas seen | Areas with enough applications to compare |
| --- | --- | --- | --- |
| zip | FLAG: needs human review | 40 | 40 (at least 5) |
| county | FLAG: needs human review | 39 | 39 (at least 5) |

- **Flag:** zip `40202` approval rate 55.7% is 77.1% of the highest group's 72.3%, below the 80.0% four-fifths line.
- **Flag:** zip `76010` approval rate 57.7% is 79.8% of the highest group's 72.3%, below the 80.0% four-fifths line.
- **Flag:** county `21111` approval rate 55.7% is 77.1% of the highest group's 72.3%, below the 80.0% four-fifths line.
- **Flag:** county `48439` approval rate 57.7% is 79.8% of the highest group's 72.3%, below the 80.0% four-fifths line.

## 3. Denial reasons

Status: **PASS: nothing flagged (not a certification)**

Denials screened: 3491; flagged: 0.

## Legal footing

As of 2026-12-04.

- Approval-rate screens: Fair Housing Act, 42 U.S.C. 3605 (residential real estate-related transactions); discriminatory-effects theory recognized in Texas Dept. of Housing and Community Affairs v. Inclusive Communities Project, 576 U.S. 519 (2015); and any state fair lending law that applies where the lender operates.
- Denial-reason screen: ECOA / Regulation B, 12 CFR Part 1002 (adverse action notification, 1002.9).

Not relied on:

- ECOA / Regulation B disparate impact: the CFPB's amendment to Regulation B, effective 2026-07-21, states that ECOA does not authorize disparate-impact liability.
- HUD's discriminatory-effects regulation, 24 CFR 100.500: HUD proposed removing it (91 FR 1475, 2026-01-14).

Legal footing is stated as of the date above. Confirm its current status with counsel before relying on it.

## Not evaluated by this test

- Counteroffers (an approval for less than was requested) are counted as approvals; their reasons are not screened.
- Pricing (rate and fee) disparities are not tested.
- Model inputs are not screened: an export shows outcomes, not which fields the deciding model used.
- Estimated race/ethnicity (BISG) is not computed; only self-reported values in the export are used.

## Disclaimer

Screening output for human review. Findings score how a recorded decision reads against this lens's configured checks; they are not a legal determination of compliance or non-compliance with any regulation, and the absence of findings is not a certification.
