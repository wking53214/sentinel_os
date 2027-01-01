"""Stated figures: a figure in a denial reason must be in the applicant's file.

Not a regulation. HERALD (https://github.com/wking53214/HERALD) reads a document and says which figures are written in it,
and where. Its signed handoff travels with the case, in the attribute `herald_handoff`, and this lens compares: the
figures in each recorded reason, and the numeric factors the deployment lists, against the figures HERALD found.

HOW IT IS SENT

Whoever submits the case runs HERALD on the applicant's file and signs the handoff (version 4) with its own export key,
addressed to this one case: audience `sentinel:<domain>:<episode_id>`. The worker holds only public keys
(SENTINEL_HERALD_KEYS, a PEM file with one or more). A handoff signed by any other key, changed after it was signed, or
addressed to another case is not used.

WHAT IT FLAGS. Every finding is a flag for a person; none blocks.

  source_file      a case not shown to have got what it asked for came with no handoff that can be used
  reason_figures   a figure in a reason is nowhere in the file, or is there only as something HERALD would not vouch for
                   ("approximately 30%")
  factor_figures   a listed factor's value is nowhere in the file, or is not a number

WHAT IT DOES NOT SHOW

* That the document is real, or whose it is. HERALD says what the text says; the submitter signs it.
* That a figure is used for the right thing. 43% in a reason matches a 43% in the file, whatever each one measures.
* A limit ("the 43% maximum") is the lender's own number and is not expected in the file. It is listed in the sealed
  entry, not flagged, so a false figure worded as a limit gets through to that list only.
* Figures HERALD does not read. It reads money, percentages, durations and counts with a unit. A bare credit score
  ("score of 612"), and a number in words ("nine late payments"), are not read: they are listed in the sealed entry as
  not read, and a credit score listed as a factor would always be flagged.

The sealed entry holds the figures the reasons state, the handoff's id and the document's hash. It holds no text of the
document and none of its other figures.
"""
from __future__ import annotations

import hashlib
import json
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from regulatory_cassette_interface import (
    ACTION_FLAG, MODE_LIVE, DecisionMaterial, RegulatoryCassette, RegulatoryCassetteConfig, RegulatoryFinding,
)

LENS_NAME = "stated-figures"
# Bump it when this file, or any file on the shared code-hash surface, changes: see Tests/test_stated_figures.py.
LENS_VERSION = "1.1.0"
ATTRIBUTE = "herald_handoff"
CHECK_SOURCE = "source_file"
CHECK_REASONS = "reason_figures"
CHECK_FACTORS = "factor_figures"
STATUS_COMPARED = "compared"
STATUS_NO_FILE = "no_usable_file"
_RULE = "Internal rule: a figure used against an applicant is in the applicant's file (not a regulation)"
_KINDS = ("amount", "percent", "duration", "quantity")

# A figure just after one of these (four words between, at most, and no punctuation), or just before one, is read as the
# lender's limit and not as a fact about the applicant.
_LIMIT_BEFORE = re.compile(
    r"(?:\bmaximum|\bminimum|\bmax|\bmin|\blimit|\bcap|\bthreshold|\bexceed(?:s|ed|ing)?|\babove|\bbelow|\bover|\bunder"
    r"|\bat least|\bat most|\b(?:more|less|greater|higher|lower) than|\brequire[sd]?)"
    r"(?:\s+[A-Za-z'/-]+){0,4}\s*$", re.IGNORECASE)
_LIMIT_AFTER = re.compile(
    r"^\s*(?:program\s+|allowed\s+|permitted\s+|required\s+)?(?:maximum|minimum|max|min|limit|cap|threshold|requirement)\b",
    re.IGNORECASE)


# A number written in digits of any script, or in words. "one" and "second" are left out: they are mostly not numbers.
_NUMBER = re.compile(
    r"\d[\d,.]*|\b(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen"
    r"|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|million|half|dozen|twice"
    r"|double|triple)(?:[\s-]+(?:and\s+)?(?:one|two|three|four|five|six|seven|eight|nine|hundred|thousand|million))*\b",
    re.IGNORECASE)


def granted_as_asked(material: DecisionMaterial) -> bool:
    """Whether the record shows that what was asked for was given. A field of the outcome that the request never named
    shows nothing, so "denied", when nobody wrote down that approval was asked for, is not read as granted."""
    return not material.mismatched_fields and set(material.outcome) <= set(material.requested or {})


def profile_label(version: str, profile: Mapping[str, Any]) -> str:
    """A version label that names one configuration: two deployments with different settings never share an identity. A
    label only. What is bound and checked is the whole content hash."""
    text = json.dumps(profile, sort_keys=True, separators=(",", ":"))
    return f"{version}+{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}"


def audience_for(domain: str, episode_id: str) -> str:
    """Who a handoff for this case is addressed to."""
    return f"sentinel:{domain}:{episode_id}"


def load_public_keys(path: str) -> Dict[str, Any]:
    """HERALD export public keys by key id, from a PEM file holding one or more."""
    from herald.handoff import export_key_id, load_export_public_key

    with open(path, "r", encoding="ascii") as handle:
        blocks = re.findall(r"-----BEGIN PUBLIC KEY-----.+?-----END PUBLIC KEY-----", handle.read(), re.DOTALL)
    if not blocks:
        raise ValueError(f"{path!r} holds no PEM public key")
    keys = [load_export_public_key(block.encode("ascii") + b"\n") for block in blocks]
    return {export_key_id(key): key for key in keys}


def _decimal(value: Any) -> Optional[Decimal]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _figure(kind: Any, value: Any) -> Optional[Tuple[str, Decimal, str]]:
    """(kind, number, unit or currency) for a HERALD claim, or None for a kind or a shape this lens does not compare."""
    if kind not in _KINDS:
        return None
    unit = ""
    if isinstance(value, Mapping):
        unit = str(value.get("currency") or value.get("unit") or "")
        value = value.get("amount", value.get("value"))
    number = _decimal(value)
    return None if number is None else (str(kind), number, unit)


def _in_file_as_ratio_or_number(value: Decimal, file: Set[Tuple[str, Decimal, str]]) -> bool:
    """Whether a factor is one of the file's figures. A ratio is compared with the file's percentages, at the precision
    the file states them: 0.4349 is its 43.5%. Anything else has to be the same number, or 0.61 would be "1 year"."""
    for kind, stated, _ in file:
        if value == stated:
            return True
        if kind != "percent":
            continue
        exponent = stated.normalize().as_tuple().exponent
        step = Decimal(1).scaleb(min(0, exponent if isinstance(exponent, int) else 0))
        try:
            if (value * 100).quantize(step, rounding=ROUND_HALF_UP) == stated:
                return True
        except InvalidOperation:  # too many digits to round: not a figure a file states
            continue
    return False


class StatedFiguresLens(RegulatoryCassette):
    MODES = (MODE_LIVE,)

    def __init__(self, trusted_keys: Mapping[str, Any], factors: Sequence[str] = ()) -> None:
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        from herald import binding

        if not trusted_keys:
            raise ValueError("the stated figures lens needs at least one HERALD export public key")
        self._keys = dict(trusted_keys)
        self._factors = tuple(factors)
        self._profile = {
            "attribute": ATTRIBUTE,
            "factors": sorted(self._factors),
            "keys": sorted(hashlib.sha256(k.public_bytes(Encoding.Raw, PublicFormat.Raw)).hexdigest()
                           for k in self._keys.values()),
            # the reader used on the reasons here; the handoff names the one used on the document
            "herald": {"version": binding.VERSION, "code_hash": binding.code_hash()},
            "action": ACTION_FLAG,
        }

    def get_config(self) -> RegulatoryCassetteConfig:
        return RegulatoryCassetteConfig(
            name=LENS_NAME, version=profile_label(LENS_VERSION, self._profile),
            description="Compares the figures in each recorded reason with the applicant's file, as read by HERALD",
            regulation=_RULE, authority="The deploying organization")

    def get_checks(self) -> Tuple[str, ...]:
        return (CHECK_SOURCE, CHECK_REASONS, CHECK_FACTORS)

    def get_profile(self) -> Dict[str, Any]:
        return self._profile

    def validate(self) -> bool:
        return bool(self._keys) and all(isinstance(f, str) and f.strip() for f in self._factors)

    def _file(self, material: DecisionMaterial) -> Tuple[Optional[Mapping[str, Any]], str]:
        """The handoff, or None and why it cannot be used."""
        from herald.handoff import EXPORT_SIGNATURE_VERSION_V4, verify_export

        handoff = material.input_fields.get(ATTRIBUTE)
        if handoff is None:
            return None, "none_sent"
        if not isinstance(handoff, Mapping) or handoff.get("export_mac_version") != EXPORT_SIGNATURE_VERSION_V4:
            return None, "not_a_version_4_handoff"
        try:
            verify_export(handoff, trusted_keys=self._keys)
            addressed_to = handoff["identity"]["audience"]
        except Exception as exc:  # whatever is wrong with it, it is not evidence
            return None, f"not_verified:{type(exc).__name__}"
        if addressed_to != audience_for(material.domain, material.subject_id):
            return None, "addressed_to_another_case"
        return handoff, ""

    def _reason_figures(self, reasons: Sequence[str]) -> Tuple[List[Tuple[Tuple[str, Decimal, str], str]], List[str], List[str]]:
        """Figures stated as facts, figures stated as limits, and the numbers HERALD did not read as either."""
        from herald import SourceDocument, extract

        facts: List[Tuple[Tuple[str, Decimal, str], str]] = []
        limits: List[str] = []
        unread: List[str] = []
        for reason in reasons:
            claims = extract.extract(SourceDocument(source_id="reason", text=reason, medium="reason")) if reason.strip() else []
            read = [False] * len(reason)
            for claim in claims:
                start, end = claim.span[0], claim.span[1]
                read[start:end] = [True] * (end - start)
                figure = _figure(claim.kind, claim.value)
                if figure is None:
                    continue
                if _LIMIT_BEFORE.search(reason[:start]) or _LIMIT_AFTER.search(reason[end:]):
                    limits.append(claim.raw)
                else:
                    facts.append((figure, claim.raw))
            unread += [m.group().rstrip(".,") for m in _NUMBER.finditer(reason) if not any(read[m.start():m.end()])]
        return facts, limits, unread

    def _assess(self, material: DecisionMaterial) -> Tuple[Dict[str, Any], List[Tuple[str, str, Dict[str, Any]]]]:
        """The entry to seal, and (check, classification, evidence) for each thing to flag."""
        facts, limits, unread = self._reason_figures(material.reasons)
        entry: Dict[str, Any] = {"limits_not_checked": limits, "numbers_not_read": unread}
        handoff, why = self._file(material)
        if handoff is None:
            entry.update(status=STATUS_NO_FILE, because=why)
            if why == "none_sent" and granted_as_asked(material):
                return entry, []  # what was asked for was granted: nothing was held against anybody
            return entry, [(CHECK_SOURCE, why.partition(":")[0], {
                "because": why, "why": "The figures in this decision could not be compared with the applicant's file."})]

        document = handoff["document"]
        file = {f for f in (_figure(c.get("kind"), c.get("value")) for c in handoff["admitted"]) if f is not None}
        not_vouched = {str(c.get("raw")) for c in handoff.get("refused") or ()}  # in the file, hedged or unclear
        absent = [raw for figure, raw in facts if figure not in file and raw not in not_vouched]
        unclear = [raw for figure, raw in facts if figure not in file and raw in not_vouched]
        entry.update(
            status=STATUS_COMPARED, handoff_id=handoff["identity"]["handoff_id"], signed_by=handoff["key_id"],
            document_sha256=document.get("content_hash"), document_standing=document.get("standing"),
            figures_in_file=[raw for figure, raw in facts if figure in file], figures_not_in_file=absent,
            figures_unclear_in_file=unclear, factors_not_in_file=[])
        findings = []
        if absent:
            findings.append((CHECK_REASONS, "figure_not_in_file", {
                "figures": absent, "why": "A recorded reason states a figure that is nowhere in the applicant's file."}))
        if unclear:
            findings.append((CHECK_REASONS, "figure_unclear_in_file", {
                "figures": unclear, "why": "A recorded reason states as fact a figure the file gives only loosely."}))
        for name in self._factors:
            value = _decimal(material.input_fields.get(name))
            if value is not None and _in_file_as_ratio_or_number(value, file):
                continue
            entry["factors_not_in_file"].append(name)
            findings.append((CHECK_FACTORS, "factor_not_a_number" if value is None else "factor_not_in_file", {
                "factor": name, "why": "A factor this decision was made on is nowhere in the applicant's file."}))
        return entry, findings

    def annotate(self, material: DecisionMaterial) -> Dict[str, Any]:
        try:
            return self._assess(material)[0]
        except Exception as exc:
            return {"status": "check_failed", "error": type(exc).__name__}

    def review(self, material: DecisionMaterial) -> List[RegulatoryFinding]:
        try:
            found = self._assess(material)[1]
        except Exception as exc:  # a check that cannot run says so; it never stops the decision
            found = [(CHECK_SOURCE, "check_failed", {"error": type(exc).__name__})]
        return [RegulatoryFinding(
            check=check, subject_id=material.subject_id, regulation=_RULE, action=ACTION_FLAG,
            classification=classification, score=1.0,
            evidence={**evidence, "score_meaning": "1.0 = the finding was made; not a measure of severity"})
            for check, classification, evidence in found]
