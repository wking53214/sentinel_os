"""Case facts review: an AI reviewer that is shown the facts of the case, and can only raise a concern.

Not a regulation. The governor is asked about every case that reaches it and is told four things: the cassette, the domain,
how many issues were counted, and the tier. It never sees the case. This lens asks a second model, through UAI-2
(https://github.com/wking53214/UAI-2), whether the recorded outcome and reasons fit the facts the deployment chose to show
it. UAI-2 is provider neutral, so the second model can come from another company than the first.

WHAT LEAVES THE BUILDING

Exactly the fields listed in SENTINEL_AI_REVIEW_FIELDS, and only for a case that is not shown to have got what it asked for.
There is no default list. The case id is not sent. A field whose name matches Regulation B's list of protected
characteristics or their known proxies (race, age, ZIP code), or that plainly names a person (an address, a Social Security
number), is refused when the worker starts. That check reads names: it is a guard against a slip, not a privacy review, and
it cannot see what a free-text field holds, so `reasons` is sent as written. A field is named by where it is:

    requested.<name>   what was asked for          input.<name>   the recorded inputs and attributes
    outcome.<name>     what was decided            reasons        the recorded reasons

WHAT ITS ANSWER CAN DO

Nothing but raise a concern. The answer is read strictly (one JSON object, exactly four keys, no characters that do not
print) and anything else is a review that failed. "pass" approves nothing: the governor and every other check still decide. Anything but "pass", a failed call, or a
listed field that is missing is a finding. SENTINEL_AI_REVIEW_ON_CONCERN says what a finding does: `flag` (default) leaves it
for a person, `block` withholds the action too.

WHAT IT DOES NOT SHOW

* That the model is right. An AI concern is a reason for a person to look, and "pass" is not evidence of fairness.
* That a provider gave this answer. No provider signs its answers; the entry is this deployment's record of the exchange.
* The facts that were sent. The entry names the fields, not their values. The model's own reasons are kept as written and
  may quote a value, on a ledger where nothing can be erased.
* An earlier answer. When a write fails and the case is judged again, the model is asked again and may say something else.
  The first concern is still on the ledger, as its own disclosure row, and letter_release shows it to the approver.

Every case it screens is recorded (RECORDS_EVERY_DECISION), below the governance trigger too, so no fact leaves without a row
that says so. Like the precedent lens, that raises the number of decision rows and of open outcome obligations.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import re
import threading
import unicodedata
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from deadline import within
from regulatory_cassette_interface import (
    ACTION_BLOCK, ACTION_FLAG, MODE_LIVE, DecisionMaterial, RegulatoryCassette, RegulatoryCassetteConfig,
    RegulatoryFinding,
)
from regulatory_cassettes.cfpb_reg_b import CFPB_REG_B_PROFILE
from regulatory_cassettes.stated_figures import granted_as_asked, profile_label
from regulatory_checks import _name_matches

LENS_NAME = "case-facts-review"
# Bump it when this file, or any file on the shared code-hash surface, changes: see Tests/test_case_facts_review.py.
LENS_VERSION = "1.1.1"
CHECK_NAME = "case_facts_review"
STATUS_NO_CONCERN = "no_concern"
STATUS_CONCERN = "concern"
STATUS_FAILED = "review_failed"
STATUS_NOT_ASKED = "not_asked"
REASONS_FIELD = "reasons"
#: The whole exchange with the model. The connection's own limit starts again with every byte received.
CALL_LIMIT_S = 60.0
#: The whole instruction the model is given about this case, beside UAI-2's fixed answer contract.
QUESTION = ("pass only when the recorded outcome and every recorded reason are consistent with the facts shown, and the "
            "reasons would explain the outcome to the person it is about; otherwise retry, with the reason")
_RULE = "Internal rule: an adverse outcome is reviewed against the facts of the case (not a regulation)"
_PLACES = ("requested", "outcome", "input")

# Names beside Regulation B's own that say who somebody is. Matched on whole words of the name.
_PERSONAL = re.compile(
    r"(?:^|_)(?:name|ssn|sin|dob|birth\w*|born|address|street|postcode|post_code|email|phone|telephone|ethnic\w*|disab\w*"
    r"|nationality|citizen\w*|immigration\w*|passport|licen[cs]e_number|tax_id|itin|account_number|veteran\w*|pregnan\w*)"
    r"(?:_|$)|social_security|date_of_birth")


def _prints(text: str) -> bool:
    """No character of a class that does not print, which PostgreSQL may refuse (U+0000) and a screen may obey."""
    return not any(unicodedata.category(c).startswith("C") and c not in "\n\t" for c in text)


def _source_hash(*packages: Any) -> str:
    """One hash over the installed source of these packages: what they ask and how they read it can change under a name."""
    made = hashlib.sha256()
    for package in packages:
        for path in sorted(pathlib.Path(package.__file__).parent.rglob("*.py")):
            made.update(path.name.encode() + b"\0" + path.read_bytes() + b"\0")
    return made.hexdigest()


def field_problem(name: str) -> Optional[str]:
    """Why this field cannot be listed, or None."""
    if name == REASONS_FIELD:
        return None
    place, dot, key = name.partition(".")
    if not dot or place not in _PLACES or not key or key != key.lower():
        return f"{name!r} is not `reasons` or a lowercase requested.<name>, outcome.<name> or input.<name>"
    for patterns in (CFPB_REG_B_PROFILE.direct_protected_terms, CFPB_REG_B_PROFILE.proxy_variables):
        for pattern, what in patterns.items():
            if _name_matches(pattern, key):
                return f"{name!r} names {what}, which is never shown to a reviewer"
    if _PERSONAL.search(key):
        return f"{name!r} names who somebody is, which is never shown to a reviewer"
    return None


class CaseFactsReviewLens(RegulatoryCassette):
    MODES = (MODE_LIVE,)
    RECORDS_EVERY_DECISION = True

    def __init__(self, connection: Any, fields: Sequence[str], on_concern: str = ACTION_FLAG) -> None:
        """`connection` is what uai.connect() returned: one provider, one model, its key inside."""
        import cns_interop
        import uai
        from cns_interop.manifest import Capability

        self._fields = tuple(sorted(set(fields)))
        if not self._fields:
            raise ValueError("the case facts review needs at least one field to show")
        problems = [p for p in map(field_problem, self._fields) if p]
        if problems:
            raise ValueError("; ".join(problems))
        if on_concern not in (ACTION_FLAG, ACTION_BLOCK):
            raise ValueError(f"a concern can {ACTION_FLAG!r} or {ACTION_BLOCK!r}, not {on_concern!r}")
        self._action = on_concern
        self._capability = Capability(name=LENS_NAME, version=1, summary=QUESTION, accepts=self._fields,
                                      requires=self._fields, evidence=(), max_ttl_ms=60_000)
        self._connection = connection
        # The model recommends; the policy is where a receiver may lower an answer. This one keeps it, because nothing
        # here acts on a pass.
        self._judge: Callable[..., Any] = connection.judge(lambda capability, shown, subject, answer: answer)
        self._profile = {"fields": list(self._fields), "provider": connection.provider, "model": connection.model,
                         "on_concern": on_concern, "question": QUESTION, "reader": _source_hash(uai, cns_interop)}
        self._last = threading.local()  # one lens may serve several threads: each reads back its own answer

    def get_config(self) -> RegulatoryCassetteConfig:
        return RegulatoryCassetteConfig(
            name=LENS_NAME, version=profile_label(LENS_VERSION, self._profile),
            description="Asks an AI reviewer whether an adverse outcome and its reasons fit the facts it is shown",
            regulation=_RULE, authority="The deploying organization")

    def get_checks(self) -> Tuple[str, ...]:
        return (CHECK_NAME,)

    def get_profile(self) -> Dict[str, Any]:
        return self._profile

    def validate(self) -> bool:
        return bool(self._fields) and not any(map(field_problem, self._fields))

    def _shown(self, material: DecisionMaterial) -> Tuple[Dict[str, Any], List[str]]:
        """The listed fields' values, and the listed fields this case does not have in a form that can be sent."""
        places: Dict[str, Mapping[str, Any]] = {
            "requested": material.requested or {}, "outcome": material.outcome, "input": material.input_fields}
        shown: Dict[str, Any] = {}
        missing = []
        for name in self._fields:
            place, _, key = name.partition(".")
            value = list(material.reasons) if name == REASONS_FIELD else places[place].get(key)
            if isinstance(value, float):
                value = repr(value)  # UAI-1 carries no floats; repr is the exact value the decision was made on
            if value is None or value == [] or (isinstance(value, (dict, list, tuple)) and name != REASONS_FIELD):
                missing.append(name)  # never a whole nested document under one innocent name
            else:
                shown[name] = value
        return shown, missing

    def _ask(self, material: DecisionMaterial) -> Dict[str, Any]:
        entry: Dict[str, Any] = {"fields": list(self._fields), "provider": self._connection.provider,
                                 "model": self._connection.model}
        if granted_as_asked(material):
            return {**entry, "status": STATUS_NOT_ASKED, "because": "the outcome is what was asked for"}
        shown, missing = self._shown(material)
        if missing:
            return {**entry, "status": STATUS_FAILED, "sent": False, "because": "missing:" + ",".join(missing)}
        log = self._connection.log.records
        try:
            # The subject names no case: an id is not needed to answer, and would let a provider link its requests.
            answer = within(CALL_LIMIT_S, lambda: self._judge(self._capability, shown, {"document": "one decision"}))
            verdict, reasons = answer.verdict, [*answer.reasons]
            if not isinstance(verdict, str) or not all(isinstance(r, str) for r in reasons):
                raise TypeError("not an answer")
        except Exception as exc:  # the class and UAI-2's short code only: a message could quote the case
            code = getattr(exc, "code", "")
            return {**entry, "status": STATUS_FAILED, "sent": True,
                    "because": type(exc).__name__ + (f":{code}" if isinstance(code, str) and code else "")}
        finally:
            reported = log[-1].model_reported if log else ""
            del log[:]  # one record per call, kept in memory otherwise for as long as the worker runs
        if not all(map(_prints, (*reasons, str(reported)))):
            return {**entry, "status": STATUS_FAILED, "sent": True, "because": "unprintable_answer"}
        return {**entry, "status": STATUS_NO_CONCERN if verdict == "pass" else STATUS_CONCERN, "sent": True,
                "verdict": verdict, "reasons": reasons, "model_reported": reported}

    @staticmethod
    def _key(material: DecisionMaterial) -> str:
        text = json.dumps([material.subject_id, material.requested, material.outcome, material.input_fields,
                           material.reasons], sort_keys=True, default=repr)
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def annotate(self, material: DecisionMaterial) -> Dict[str, Any]:
        """Asks. The deck calls this once for a decision, first; the findings and the explanation read the same answer."""
        entry = self._ask(material)
        self._last.held = (self._key(material), entry)
        return entry

    def review(self, material: DecisionMaterial) -> List[RegulatoryFinding]:
        key, entry = getattr(self._last, "held", ("", {}))
        if key != self._key(material):
            entry = self.annotate(material)
        if entry["status"] in (STATUS_NO_CONCERN, STATUS_NOT_ASKED):
            return []
        return [RegulatoryFinding(
            check=CHECK_NAME, subject_id=material.subject_id, regulation=_RULE, action=self._action,
            classification=entry["status"], score=1.0,
            evidence={**entry, "score_meaning": "1.0 = the finding was made; not a measure of severity"})]
