#!/usr/bin/env python3
"""
fair_lending_test -- a standalone fair lending test over a lender's own
decision export (a CSV of approvals and denials).

WHY THIS EXISTS
---------------
The governed path (sentinel_worker.py -> GovernanceHarness) writes a
decision to the ledger only when the decision shows an integrity issue,
so the ledger alone cannot answer "what is your approval rate by group".
The cohort checks that do exist (obligation_sweep.py) measure loan
performance over a 3-year horizon and need a twin and a scheduled sweep.
A fair lending test of underwriting, the kind a state attorney general
asks for, needs every decision, approvals included, at decision time.

This module runs that test on a file the lender already has. It needs no
ledger, no twin, no database and no network. It reuses the existing
checkers in regulatory_checks.py unchanged:

  * approval rate by applicant group  -> check_statistical_outcome_equity
  * approval rate by ZIP and county   -> check_geographic_outcome_equity
  * denial reason specificity         -> check_reason_specificity

and turns their findings into one report.

LEGAL FOOTING
-------------
The two approval-rate screens cite the Fair Housing Act and state law,
not ECOA / Regulation B. As of LEGAL_FOOTING_AS_OF, the CFPB's amended
Regulation B states that ECOA does not authorize disparate-impact
liability, and HUD has proposed removing its own discriminatory-effects
regulation. Neither is relied on here; see LEGAL_FOOTING. The denial
reason screen still cites Regulation B 1002.9, whose specific-reasons
requirement is unchanged.

Every finding is a screening signal for human review, never a legal
determination (SCREENING_DISCLAIMER rides in every report).
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from regulatory_cassettes.cfpb_reg_b import CFPB_REG_B_PROFILE
from regulatory_checks import RegulationCheckProfile

REPORT_KIND = "sentinel_os.fair_lending_test"
REPORT_VERSION = 1

# The date the legal footing below was last checked. A report states it,
# so nobody reads a stale citation as current.
LEGAL_FOOTING_AS_OF = "2026-12-04"

FAIR_HOUSING_REGULATION = (
    "Fair Housing Act, 42 U.S.C. 3605 (residential real estate-related "
    "transactions); discriminatory-effects theory recognized in Texas "
    "Dept. of Housing and Community Affairs v. Inclusive Communities "
    "Project, 576 U.S. 519 (2015); and any state fair lending law that "
    "applies where the lender operates"
)

# Only `regulation` matters to the two cohort checkers; the rest of the
# profile is the dataclass default and is never read by them.
FAIR_HOUSING_SCREEN_PROFILE = RegulationCheckProfile(regulation=FAIR_HOUSING_REGULATION)

LEGAL_FOOTING: Dict[str, Any] = {
    "as_of": LEGAL_FOOTING_AS_OF,
    "approval_rate_screens": FAIR_HOUSING_REGULATION,
    "denial_reason_screen": CFPB_REG_B_PROFILE.regulation,
    "not_relied_on": [
        "ECOA / Regulation B disparate impact: the CFPB's amendment to "
        "Regulation B, effective 2026-07-21, states that ECOA does not "
        "authorize disparate-impact liability.",
        "HUD's discriminatory-effects regulation, 24 CFR 100.500: HUD "
        "proposed removing it (91 FR 1475, 2026-01-14).",
    ],
    "verify": "Legal footing is stated as of the date above. Confirm its "
              "current status with counsel before relying on it.",
}

# ---------------------------------------------------------------------------
# The column contract. A lender export uses the first name present.
# ---------------------------------------------------------------------------

ID_COLUMNS = ("loan_number", "application_id", "uli")
DECISION_COLUMNS = ("decision", "action_taken")
ZIP_COLUMNS = ("property_zip",)
COUNTY_COLUMNS = ("property_county_fips", "county_code")
REASON_COLUMNS = ("adverse_action_reason",)
GROUP_COLUMNS = ("applicant_race_ethnicity",)

# Words a lender's own system writes, plus HMDA action_taken codes
# (1 originated, 2 approved not accepted, 8 preapproval approved not
# accepted; 3 denied, 7 preapproval denied). Anything else (withdrawn,
# incomplete, purchased loan) is outside an approval-rate test and is
# skipped with its reason stated.
FAVORABLE_DECISIONS = frozenset({"approved", "originated", "approved_not_accepted",
                                 "1", "2", "8"})
UNFAVORABLE_DECISIONS = frozenset({"denied", "3", "7"})

# Self-report values that mean "no answer"; such a row stays in every
# other screen but does not count toward the group screen.
_NO_GROUP_PREFIXES = ("information not provided", "not provided",
                      "not applicable", "n/a", "unknown")

# A denial reason cell may hold several reasons.
_REASON_SEPARATORS = (";", "|")


@dataclass(frozen=True)
class DecisionRow:
    """One usable decision from the export.

    favorable -- True for an approval, False for a denial.
    group     -- the applicant's self-reported race/ethnicity label, or
                 None when the export has none for this row.
    inputs    -- the row's other non-empty columns, which the reason
                 screen uses to credit a reason that names a case field.
                 The group column is never included: protected data does
                 not feed the reason screen.
    """

    row_number: int
    subject_id: str
    favorable: bool
    decision_raw: str
    zip_code: Optional[str]
    county_fips: Optional[str]
    reasons: Tuple[str, ...]
    group: Optional[str]
    inputs: Dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class LoadedExport:
    """A parsed export plus everything a report must say about the file
    itself: what was read, what was used, and what was skipped and why."""

    source_name: str
    rows_read: int
    rows: Tuple[DecisionRow, ...]
    skipped: Tuple[Dict[str, Any], ...]
    columns: Dict[str, Optional[str]]


def _first_present(header: List[str], candidates: Tuple[str, ...]) -> Optional[str]:
    lowered = {h.strip().lower(): h for h in header}
    for name in candidates:
        if name in lowered:
            return lowered[name]
    return None


def _normalize_zip(value: str) -> Optional[str]:
    digits = "".join(ch for ch in value if ch.isdigit())
    return digits[:5] if len(digits) >= 5 else None


def _normalize_county(value: str) -> Optional[str]:
    """Five-digit county FIPS. A spreadsheet that dropped the leading zero
    (a four-digit value) is padded back; anything else is unusable."""
    digits = value.strip()
    if not digits.isdigit():
        return None
    if len(digits) == 4:
        digits = "0" + digits
    return digits if len(digits) == 5 else None


def _normalize_group(value: str) -> Optional[str]:
    text = " ".join(value.strip().lower().split())
    if not text or text.startswith(_NO_GROUP_PREFIXES):
        return None
    return text


def _split_reasons(value: str) -> Tuple[str, ...]:
    text = value
    for sep in _REASON_SEPARATORS:
        text = text.replace(sep, "\n")
    return tuple(part.strip() for part in text.split("\n") if part.strip())


def load_decision_export(data: bytes, source_name: str) -> LoadedExport:
    """Parse a lender decision export.

    Raises ValueError when the file as a whole cannot be tested (no id
    column, no decision column). A row that cannot be used is skipped and
    listed with its reason, never silently dropped: blank id, a decision
    outside the approve/deny set, or an id already seen (counting one
    application twice would distort every rate).
    """
    text = data.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    header = list(reader.fieldnames or [])
    columns = {
        "id": _first_present(header, ID_COLUMNS),
        "decision": _first_present(header, DECISION_COLUMNS),
        "zip": _first_present(header, ZIP_COLUMNS),
        "county": _first_present(header, COUNTY_COLUMNS),
        "reason": _first_present(header, REASON_COLUMNS),
        "group": _first_present(header, GROUP_COLUMNS),
    }
    if columns["id"] is None:
        raise ValueError(f"export has no id column; expected one of {list(ID_COLUMNS)}")
    if columns["decision"] is None:
        raise ValueError(f"export has no decision column; expected one of {list(DECISION_COLUMNS)}")

    rows: List[DecisionRow] = []
    skipped: List[Dict[str, Any]] = []
    seen: set = set()
    rows_read = 0
    for row_number, raw in enumerate(reader, start=2):  # row 1 is the header
        rows_read += 1
        subject_id = (raw.get(columns["id"]) or "").strip()
        decision_raw = (raw.get(columns["decision"]) or "").strip()
        decision = decision_raw.lower()
        if not subject_id:
            skipped.append({"row": row_number, "id": None, "reason": "blank id"})
            continue
        if subject_id in seen:
            skipped.append({"row": row_number, "id": subject_id,
                            "reason": "duplicate id; first occurrence kept"})
            continue
        if decision in FAVORABLE_DECISIONS:
            favorable = True
        elif decision in UNFAVORABLE_DECISIONS:
            favorable = False
        else:
            skipped.append({"row": row_number, "id": subject_id,
                            "reason": f"decision {decision_raw!r} is not an approval "
                                      f"or a denial"})
            continue
        seen.add(subject_id)

        def cell(key: str, raw: Dict[str, Any] = raw) -> str:
            name = columns[key]
            return (raw.get(name) or "").strip() if name else ""

        inputs = {
            name: (value or "").strip()
            for name, value in raw.items()
            if name and name != columns["group"] and (value or "").strip()
        }
        rows.append(DecisionRow(
            row_number=row_number,
            subject_id=subject_id,
            favorable=favorable,
            decision_raw=decision_raw,
            zip_code=_normalize_zip(cell("zip")) if cell("zip") else None,
            county_fips=_normalize_county(cell("county")) if cell("county") else None,
            reasons=_split_reasons(cell("reason")),
            group=_normalize_group(cell("group")) if cell("group") else None,
            inputs=inputs,
        ))
    return LoadedExport(source_name=source_name, rows_read=rows_read,
                        rows=tuple(rows), skipped=tuple(skipped), columns=columns)
