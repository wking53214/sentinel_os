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

and turns their findings into one report, sealed with a SHA-256 digest
and, when a key is configured, an HMAC-SHA256 tag (seal_report).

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

USAGE
-----
    python3 fair_lending_test.py EXPORT.csv [--out-prefix PATH] [--require-signature]
    python3 fair_lending_test.py --verify REPORT.json

Writes PREFIX.json (the sealed record) and PREFIX.md (the readable
report). PREFIX defaults to the export's own path plus
".fair_lending_report". An existing output file is never overwritten.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import hmac
import io
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from governance.authorized_by_attestation import key_fingerprint
from regulatory_cassette_interface import (
    SCREENING_DISCLAIMER,
    DecisionMaterial,
    RegulatoryFinding,
)
from regulatory_cassettes.cfpb_reg_b import CFPB_REG_B_PROFILE, CHECK_REASON_SPECIFICITY
from regulatory_checks import (
    MIN_OBSERVATIONS_PER_GEOGRAPHY_GROUP,
    CohortDecision,
    GeographicCohortDecision,
    RegulationCheckProfile,
    check_geographic_outcome_equity,
    check_reason_specificity,
    check_statistical_outcome_equity,
)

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


# ---------------------------------------------------------------------------
# The three screens
# ---------------------------------------------------------------------------

CHECK_APPROVAL_RATE_BY_GROUP = "approval_rate_by_group_four_fifths"
CHECK_APPROVAL_RATE_BY_GEOGRAPHY = "approval_rate_by_geography_four_fifths"

STATUS_FLAG = "flag"
STATUS_INDETERMINATE = "indeterminate"
STATUS_PASS = "pass"
STATUS_NOT_EVALUATED = "not_evaluated"

# Worst first: an overall status is the worst status of any screen.
_STATUS_ORDER = (STATUS_FLAG, STATUS_INDETERMINATE, STATUS_NOT_EVALUATED, STATUS_PASS)

# The Provenance Rule: every claim is stamped verified, attested, or
# estimated. A lender export is the lender's own statement of what it
# decided and why, so everything read from it is attested.
PROVENANCE_ATTESTED = "attested"


def _cohort_status(findings: List[RegulatoryFinding]) -> str:
    classes = {f.classification for f in findings}
    if "four_fifths_adverse_impact" in classes:
        return STATUS_FLAG
    if any(c.startswith("indeterminate") for c in classes):
        return STATUS_INDETERMINATE
    return STATUS_PASS


def _rate_table(pairs: List[Tuple[str, bool]]) -> List[Dict[str, Any]]:
    """Applications, approvals and approval rate per group: descriptive
    counts shown beside the check's own findings, never a finding."""
    apps: Dict[str, int] = {}
    approvals: Dict[str, int] = {}
    for group, favorable in pairs:
        apps[group] = apps.get(group, 0) + 1
        if favorable:
            approvals[group] = approvals.get(group, 0) + 1
    return [
        {"group": g, "applications": apps[g], "approvals": approvals.get(g, 0),
         "approval_rate": round(approvals.get(g, 0) / apps[g], 4)}
        for g in sorted(apps)
    ]


def screen_approval_rate_by_group(rows: Tuple[DecisionRow, ...]) -> Dict[str, Any]:
    """Four-fifths screen on approval rates across the applicant's
    self-reported race/ethnicity. A self-report is a one-category
    distribution, exactly the form check_statistical_outcome_equity
    already accepts."""
    usable = [r for r in rows if r.group]
    if not usable:
        return {
            "check": CHECK_APPROVAL_RATE_BY_GROUP,
            "status": STATUS_NOT_EVALUATED,
            "provenance": None,
            "why_not_evaluated": "the export carries no applicant race/ethnicity "
                                 "values (column applicant_race_ethnicity absent "
                                 "or empty)",
            "what_would_close_it": "add the applicant's self-reported race and "
                                   "ethnicity, as collected for HMDA, as an "
                                   "applicant_race_ethnicity column and run the "
                                   "test again",
            "findings": [],
        }
    cohort = [CohortDecision(subject_id=r.subject_id, favorable_outcome=r.favorable,
                             group_distribution={r.group: 1.0}) for r in usable]
    findings = check_statistical_outcome_equity(
        cohort, FAIR_HOUSING_SCREEN_PROFILE, check_name=CHECK_APPROVAL_RATE_BY_GROUP)
    return {
        "check": CHECK_APPROVAL_RATE_BY_GROUP,
        "status": _cohort_status(findings),
        "provenance": PROVENANCE_ATTESTED,
        "provenance_basis": "self-reported by the applicant, as supplied in "
                            "the lender's export",
        "decisions_compared": len(usable),
        "decisions_without_group": len(rows) - len(usable),
        "groups": _rate_table([(r.group, r.favorable) for r in usable]),
        "findings": [f.as_dict() for f in findings],
    }


def screen_approval_rate_by_geography(rows: Tuple[DecisionRow, ...]) -> Dict[str, Any]:
    """Four-fifths screen on approval rates across property ZIP and
    county, both tiers at once (check_geographic_outcome_equity)."""
    usable = [r for r in rows if r.zip_code or r.county_fips]
    if not usable:
        return {
            "check": CHECK_APPROVAL_RATE_BY_GEOGRAPHY,
            "status": STATUS_NOT_EVALUATED,
            "provenance": None,
            "why_not_evaluated": "the export carries no usable property ZIP or "
                                 "county FIPS values",
            "what_would_close_it": "add property_zip and/or property_county_fips "
                                   "columns and run the test again",
            "findings": [],
        }
    cohort = [GeographicCohortDecision(subject_id=r.subject_id, favorable_outcome=r.favorable,
                                       zip_code=r.zip_code, county_fips=r.county_fips)
              for r in usable]
    findings = check_geographic_outcome_equity(
        cohort, FAIR_HOUSING_SCREEN_PROFILE, check_name=CHECK_APPROVAL_RATE_BY_GEOGRAPHY)
    # Screen status is the worst tier status; each tier's own status is
    # stated too, so a lender in one county is not read as failing.
    tiers = {}
    for tier, values in (("zip", [(r.zip_code, r.favorable) for r in usable if r.zip_code]),
                         ("county", [(r.county_fips, r.favorable) for r in usable if r.county_fips])):
        table = _rate_table(values)
        # A finding with no tier (too few decisions overall) covers both.
        tier_findings = [f for f in findings if f.evidence.get("tier") in (tier, None)]
        tiers[tier] = {
            "status": _cohort_status(tier_findings),
            "decisions": len(values),
            "groups_seen": len(table),
            "groups_compared": sum(1 for t in table
                                   if t["applications"] >= MIN_OBSERVATIONS_PER_GEOGRAPHY_GROUP),
            "minimum_applications_to_compare": MIN_OBSERVATIONS_PER_GEOGRAPHY_GROUP,
            "groups": table,
        }
    return {
        "check": CHECK_APPROVAL_RATE_BY_GEOGRAPHY,
        "status": _cohort_status(findings),
        "provenance": PROVENANCE_ATTESTED,
        "provenance_basis": "property location as supplied in the lender's export",
        "decisions_compared": len(usable),
        "decisions_without_geography": len(rows) - len(usable),
        "tiers": tiers,
        "findings": [f.as_dict() for f in findings],
    }


def screen_denial_reasons(rows: Tuple[DecisionRow, ...],
                          decision_column: str) -> Dict[str, Any]:
    """Regulation B 1002.9 specific-reasons screen on every denial, using
    the Reg B lens's own profile and checker unchanged. A denial with no
    reason on file is reported as "missing" (the denied request is the
    mismatch the checker needs to see)."""
    denials = [r for r in rows if not r.favorable]
    if not denials:
        return {
            "check": CHECK_REASON_SPECIFICITY,
            "status": STATUS_NOT_EVALUATED,
            "provenance": None,
            "why_not_evaluated": "the export contains no denials",
            "what_would_close_it": "nothing to close: there were no denials to screen",
            "findings": [],
        }
    findings: List[RegulatoryFinding] = []
    flagged_ids = set()
    for r in denials:
        material = DecisionMaterial(
            subject_id=r.subject_id, domain="mortgage", reasons=r.reasons,
            input_fields=dict(r.inputs), mismatched_fields=(decision_column,),
            outcome={decision_column: r.decision_raw}, source="lender_export")
        row_findings = check_reason_specificity(
            material, CFPB_REG_B_PROFILE, check_name=CHECK_REASON_SPECIFICITY)
        if row_findings:
            flagged_ids.add(r.subject_id)
            findings.extend(row_findings)
    by_class: Dict[str, int] = {}
    for f in findings:
        by_class[f.classification] = by_class.get(f.classification, 0) + 1
    return {
        "check": CHECK_REASON_SPECIFICITY,
        "status": STATUS_FLAG if findings else STATUS_PASS,
        "provenance": PROVENANCE_ATTESTED,
        "provenance_basis": "denial reason text as supplied in the lender's export",
        "denials_screened": len(denials),
        "denials_flagged": len(flagged_ids),
        "findings_by_classification": dict(sorted(by_class.items())),
        "findings": [f.as_dict() for f in findings],
    }


# What this test does not look at, stated in every report so nobody reads
# silence as a clean result.
NOT_EVALUATED = (
    "Counteroffers (an approval for less than was requested) are counted as "
    "approvals; their reasons are not screened.",
    "Pricing (rate and fee) disparities are not tested.",
    "Model inputs are not screened: an export shows outcomes, not which "
    "fields the deciding model used.",
    "Estimated race/ethnicity (BISG) is not computed; only self-reported "
    "values in the export are used.",
)


def run_fair_lending_test(export: LoadedExport, input_sha256: str,
                          generated_at: str) -> Dict[str, Any]:
    """Run all three screens and return the report body (unsigned).

    input_sha256 is the full SHA-256 of the exact bytes read, so the
    report names the file it judged. generated_at is passed in rather
    than read from the clock so the same input always yields the same
    body.
    """
    screens = {
        "approval_rate_by_group": screen_approval_rate_by_group(export.rows),
        "approval_rate_by_geography": screen_approval_rate_by_geography(export.rows),
        "denial_reason_specificity": screen_denial_reasons(
            export.rows, export.columns["decision"] or "decision"),
    }
    statuses = {name: s["status"] for name, s in screens.items()}
    overall = min(statuses.values(), key=_STATUS_ORDER.index)
    approvals = sum(1 for r in export.rows if r.favorable)
    return {
        "report_kind": REPORT_KIND,
        "report_version": REPORT_VERSION,
        "generated_at": generated_at,
        "input": {
            "source_name": export.source_name,
            "sha256": input_sha256,
            "rows_read": export.rows_read,
            "rows_used": len(export.rows),
            "approvals": approvals,
            "denials": len(export.rows) - approvals,
            "rows_skipped": list(export.skipped),
            "columns_used": dict(export.columns),
        },
        "legal_footing": LEGAL_FOOTING,
        "overall_status": overall,
        "screen_status": statuses,
        "screens": screens,
        "not_evaluated": list(NOT_EVALUATED),
        "disclaimer": SCREENING_DISCLAIMER,
    }


# ---------------------------------------------------------------------------
# The seal: a full SHA-256 digest of the report body, plus an HMAC-SHA256
# tag when a key is configured.
# ---------------------------------------------------------------------------
#
# WHAT THE SEAL ESTABLISHES: the body has not changed since it was sealed,
# and (when signed) it was sealed by a holder of the key named by key_id.
# WHAT IT DOES NOT: the tag is symmetric, so anyone holding the key can
# produce one; it is not a public-key signature, and it says nothing about
# whether the lender's export was truthful. An unsigned seal only catches
# accidental change: anyone can recompute a bare digest.

ENV_REPORT_KEY = "SENTINEL_REPORT_SIGNING_KEY"
ENV_REPORT_KEY_FILE = "SENTINEL_REPORT_SIGNING_KEY_FILE"
_SEAL_DOMAIN = b"sentinel_os.fair_lending_report.v1"
SEAL_ALGORITHM = "HMAC-SHA256"

VERIFY_OK = "ok"
VERIFY_UNSIGNED_INTACT = "unsigned_intact"
VERIFY_ALTERED = "altered"
VERIFY_UNKNOWN_KEY = "unknown_key"
VERIFY_NO_SEAL = "no_seal"


def report_signing_key() -> Optional[bytes]:
    """The configured report key, or None. Same resolution and fail-loud
    posture as governance.authorized_by_attestation.attestation_key: the
    variable itself, else a file it names; a named file that is missing or
    empty is a misconfiguration, never "no key". There is no default key."""
    raw = os.environ.get(ENV_REPORT_KEY)
    if raw:
        return raw.encode("utf-8")
    path = os.environ.get(ENV_REPORT_KEY_FILE)
    if path:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                contents = handle.read().strip()
        except OSError as exc:
            raise RuntimeError(f"{ENV_REPORT_KEY_FILE}={path!r} is set but the file "
                               f"could not be read ({exc.__class__.__name__}: {exc})") from exc
        if not contents:
            raise RuntimeError(f"{ENV_REPORT_KEY_FILE}={path!r} is set but the file is "
                               f"empty; a zero-length key is not a key")
        return contents.encode("utf-8")
    return None


def canonical_body_bytes(body: Dict[str, Any]) -> bytes:
    return json.dumps(body, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _tag(key: bytes, body_bytes: bytes) -> str:
    return hmac.new(key, _SEAL_DOMAIN + b"\x00" + body_bytes, hashlib.sha256).hexdigest()


def seal_report(body: Dict[str, Any], key: Optional[bytes]) -> Dict[str, Any]:
    """Return the report: the body plus a "seal" entry."""
    if "seal" in body:
        raise ValueError("report body already carries a seal")
    body_bytes = canonical_body_bytes(body)
    seal: Dict[str, Any] = {
        "body_sha256": hashlib.sha256(body_bytes).hexdigest(),
        "signed": key is not None,
        "algorithm": SEAL_ALGORITHM if key is not None else None,
        "key_id": key_fingerprint(key) if key is not None else None,
        "tag": _tag(key, body_bytes) if key is not None else None,
        "meaning": (
            "signed: the body is unchanged since sealing and was sealed by a "
            "holder of the key named by key_id (a shared-key tag, not a "
            "public-key signature)" if key is not None else
            "UNSIGNED: the digest catches accidental change only; anyone can "
            "recompute it. Configure SENTINEL_REPORT_SIGNING_KEY to sign."),
    }
    report = dict(body)
    report["seal"] = seal
    return report


def verify_report(report: Dict[str, Any], keys: List[bytes]) -> Dict[str, Any]:
    """Check a sealed report. keys is every key the verifier trusts; the
    seal's key_id picks the one to try."""
    seal = report.get("seal")
    if not isinstance(seal, dict):
        return {"status": VERIFY_NO_SEAL, "detail": "report carries no seal"}
    body = {k: v for k, v in report.items() if k != "seal"}
    body_bytes = canonical_body_bytes(body)
    if not hmac.compare_digest(hashlib.sha256(body_bytes).hexdigest(),
                               str(seal.get("body_sha256", ""))):
        return {"status": VERIFY_ALTERED, "detail": "body digest does not match the seal"}
    if not seal.get("signed"):
        return {"status": VERIFY_UNSIGNED_INTACT,
                "detail": "digest matches; the report was never signed"}
    by_id = {key_fingerprint(k): k for k in keys}
    key = by_id.get(seal.get("key_id"))
    if key is None:
        return {"status": VERIFY_UNKNOWN_KEY,
                "detail": f"no trusted key has id {seal.get('key_id')!r}"}
    if not hmac.compare_digest(_tag(key, body_bytes), str(seal.get("tag", ""))):
        return {"status": VERIFY_ALTERED, "detail": "tag does not match"}
    return {"status": VERIFY_OK, "detail": f"signed by key {seal['key_id']}, body unchanged"}


# ---------------------------------------------------------------------------
# Plain-language rendering
# ---------------------------------------------------------------------------

_STATUS_WORDS = {
    STATUS_FLAG: "FLAG: needs human review",
    STATUS_INDETERMINATE: "INDETERMINATE: not enough data to judge",
    STATUS_PASS: "PASS: nothing flagged (not a certification)",
    STATUS_NOT_EVALUATED: "NOT EVALUATED",
}
_EXAMPLE_LIMIT = 10


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _render_not_evaluated(screen: Dict[str, Any]) -> List[str]:
    return [f"- Why: {screen['why_not_evaluated']}",
            f"- What would close it: {screen['what_would_close_it']}", ""]


def render_markdown(report: Dict[str, Any]) -> str:
    """The report as a document a lender, a consultant or an examiner can
    read. Everything here is drawn from the sealed JSON; the JSON is the
    record."""
    inp = report["input"]
    seal = report.get("seal") or {}
    out: List[str] = ["# Fair lending test report", ""]
    out += [f"Generated {report['generated_at']} | report version {report['report_version']}", ""]
    if seal.get("signed"):
        out.append(f"**Sealed and signed** ({seal['algorithm']}, key {seal['key_id']}). "
                   f"Body SHA-256 `{seal['body_sha256']}`.")
    else:
        out.append(f"**UNSIGNED.** Body SHA-256 `{seal.get('body_sha256')}`. "
                   "The digest catches accidental change only.")
    out += ["", "## Input", "",
            f"- File: `{inp['source_name']}`",
            f"- File SHA-256: `{inp['sha256']}`",
            f"- Rows read: {inp['rows_read']}; used: {inp['rows_used']} "
            f"({inp['approvals']} approvals, {inp['denials']} denials); "
            f"skipped: {len(inp['rows_skipped'])}", ""]
    if inp["rows_skipped"]:
        out.append("Skipped rows (first ten):")
        out += [f"- row {s['row']}: {s['reason']}" for s in inp["rows_skipped"][:_EXAMPLE_LIMIT]]
        out.append("")

    out += ["## Result", "", f"**Overall: {_STATUS_WORDS[report['overall_status']]}**", ""]
    out += [f"- {name.replace('_', ' ')}: {_STATUS_WORDS[status]}"
            for name, status in report["screen_status"].items()]
    out.append("")

    group = report["screens"]["approval_rate_by_group"]
    out += ["## 1. Approval rate by applicant race/ethnicity", "",
            f"Status: **{_STATUS_WORDS[group['status']]}**", ""]
    if group["status"] == STATUS_NOT_EVALUATED:
        out += _render_not_evaluated(group)
    else:
        out += [f"Provenance: {group['provenance']} ({group['provenance_basis']}). "
                f"Decisions compared: {group['decisions_compared']}; without a "
                f"self-report: {group['decisions_without_group']}.", "",
                "| Group | Applications | Approvals | Approval rate |",
                "| --- | --- | --- | --- |"]
        out += [f"| {g['group']} | {g['applications']} | {g['approvals']} | {_pct(g['approval_rate'])} |"
                for g in group["groups"]]
        out.append("")
        out += _render_cohort_findings(group["findings"])

    geo = report["screens"]["approval_rate_by_geography"]
    out += ["## 2. Approval rate by property location", "",
            f"Status: **{_STATUS_WORDS[geo['status']]}**", ""]
    if geo["status"] == STATUS_NOT_EVALUATED:
        out += _render_not_evaluated(geo)
    else:
        out += [f"Provenance: {geo['provenance']} ({geo['provenance_basis']}).", "",
                "| Level | Status | Areas seen | Areas with enough applications to compare |",
                "| --- | --- | --- | --- |"]
        out += [f"| {tier} | {_STATUS_WORDS[t['status']]} | {t['groups_seen']} | "
                f"{t['groups_compared']} (at least {t['minimum_applications_to_compare']}) |"
                for tier, t in geo["tiers"].items()]
        out.append("")
        out += _render_cohort_findings(geo["findings"])

    reasons = report["screens"]["denial_reason_specificity"]
    out += ["## 3. Denial reasons", "",
            f"Status: **{_STATUS_WORDS[reasons['status']]}**", ""]
    if reasons["status"] == STATUS_NOT_EVALUATED:
        out += _render_not_evaluated(reasons)
    else:
        out += [f"Denials screened: {reasons['denials_screened']}; flagged: "
                f"{reasons['denials_flagged']}.", ""]
        if reasons["findings_by_classification"]:
            out += [f"- {cls}: {n}" for cls, n in reasons["findings_by_classification"].items()]
            out += ["", f"Examples (first {_EXAMPLE_LIMIT}):", ""]
            for f in reasons["findings"][:_EXAMPLE_LIMIT]:
                text = f["evidence"].get("reason") or "(no reason on file)"
                out.append(f"- `{f['subject_id']}` {f['classification']}: \"{text}\"")
            out.append("")

    footing = report["legal_footing"]
    out += ["## Legal footing", "", f"As of {footing['as_of']}.", "",
            f"- Approval-rate screens: {footing['approval_rate_screens']}.",
            f"- Denial-reason screen: {footing['denial_reason_screen']}.", "",
            "Not relied on:", ""]
    out += [f"- {line}" for line in footing["not_relied_on"]]
    out += ["", footing["verify"], "", "## Not evaluated by this test", ""]
    out += [f"- {line}" for line in report["not_evaluated"]]
    out += ["", "## Disclaimer", "", report["disclaimer"], ""]
    return "\n".join(out)


def _render_cohort_findings(findings: List[Dict[str, Any]]) -> List[str]:
    lines: List[str] = []
    for f in findings:
        ev = f["evidence"]
        if f["classification"] == "four_fifths_adverse_impact":
            where = f"{ev['tier']} " if "tier" in ev else ""
            lines.append(
                f"- **Flag:** {where}`{ev['group']}` approval rate "
                f"{_pct(ev['group_favorable_rate'])} is {_pct(ev['ratio'])} of the "
                f"highest group's {_pct(ev['highest_group_favorable_rate'])}, below the "
                f"{_pct(ev['threshold'])} four-fifths line.")
        else:
            where = f" ({ev['tier']})" if "tier" in ev else ""
            lines.append(f"- Indeterminate{where}: {ev['detail']}")
    if findings:
        lines.append("")
    return lines


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def run_file(path: str, key: Optional[bytes],
             generated_at: Optional[str] = None) -> Dict[str, Any]:
    """Load, test and seal one export file. Returns the sealed report."""
    with open(path, "rb") as handle:
        data = handle.read()
    export = load_decision_export(data, os.path.basename(path))
    body = run_fair_lending_test(
        export, hashlib.sha256(data).hexdigest(),
        generated_at or datetime.now(timezone.utc).isoformat(timespec="seconds"))
    return seal_report(body, key)


def _write_new(path: str, text: str) -> None:
    """Write a file that must not already exist, so an earlier report is
    never replaced by a later one."""
    with open(path, "x", encoding="utf-8") as handle:
        handle.write(text)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fair lending test over a lender decision export (CSV).")
    parser.add_argument("export", nargs="?", help="the lender's decision export (CSV)")
    parser.add_argument("--out-prefix", help="output path prefix (default: EXPORT.fair_lending_report)")
    parser.add_argument("--require-signature", action="store_true",
                        help=f"refuse to write an unsigned report ({ENV_REPORT_KEY} must be set)")
    parser.add_argument("--verify", metavar="REPORT_JSON",
                        help=f"check a sealed report against the key in {ENV_REPORT_KEY}")
    args = parser.parse_args(argv)

    key = report_signing_key()
    if args.verify:
        with open(args.verify, "r", encoding="utf-8") as handle:
            report = json.load(handle)
        result = verify_report(report, [key] if key else [])
        print(f"{result['status']}: {result['detail']}")
        return {VERIFY_OK: 0, VERIFY_UNSIGNED_INTACT: 2}.get(result["status"], 1)

    if not args.export:
        parser.error("an export file is required (or use --verify)")
    if args.require_signature and key is None:
        print(f"refusing: --require-signature is set and {ENV_REPORT_KEY} is not", file=sys.stderr)
        return 1
    report = run_file(args.export, key)
    prefix = args.out_prefix or (args.export + ".fair_lending_report")
    json_path, md_path = prefix + ".json", prefix + ".md"
    for path in (json_path, md_path):
        if os.path.exists(path):
            print(f"refusing: {path} already exists; choose another --out-prefix",
                  file=sys.stderr)
            return 1
    _write_new(json_path, json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    _write_new(md_path, render_markdown(report))
    print(f"overall: {report['overall_status']}")
    for name, status in report["screen_status"].items():
        print(f"  {name}: {status}")
    print(f"wrote {json_path}\nwrote {md_path}")
    if not report["seal"]["signed"]:
        print(f"note: report is UNSIGNED; set {ENV_REPORT_KEY} to sign it", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
