"""A decision letter leaves only as written, for the decision on the ledger, with a grant for that exact text.

Sentinel records decisions. It sends no letters, and nothing here changes that: this is the step a program that does send
them calls first. Two questions are asked, in this order.

1. Is this letter about the decision in force? (check_letter, the ledger)
   The newest decision for the episode exists, its hash and signature hold under a key held here, the governor did not
   withhold it, nobody superseded, overrode or escalated it, the episode the caller has is the one that was judged, and
   every recorded reason is in the letter in the recorded words, as a line or paragraph of its own. A lead-in that ends in
   a colon may stand before it ("Reason for the decision: ..."). The letter is plain text.

2. Has somebody with the authority to send it approved exactly these words? (release_letter, ZTS)
   ZTS (https://github.com/wking53214/ZTS) asks Enforcer for a one-time grant bound to the text, the decision's hash and
   the identity of the sender. The issuer of that grant is the authority. It is not Sentinel, and not this module.

The decision is read again after the grant arrives, because a person may take a day to approve a letter and the decision may
have been corrected by then. ZTS removes wording it treats as filler ("Thank you", "We are"). A letter it would change is
refused here, never sent changed: write it so that ZTS leaves it alone.

WHAT IT DOES NOT SHOW

* That the letter is true, complete or lawful. It has the recorded reasons in it; what else it says, a wrong outcome or
  a sentence that takes a reason back included, is for the approver, who is given the recorded outcome to compare.
* That a letter was sent once. Each grant works once; a second grant for the same decision sends a second letter.
* Anything on Sentinel's ledger. The release is recorded in ZTS's own ledger, under the decision's hash.
* A correction recorded between the second reading and the delivery itself, which is a moment, not a day.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Mapping, Optional, Sequence

from governance.authorized_by_attestation import STATUS_OK
from governance_harness import EPISODE_DIGEST_KEY, episode_digest

NO_DECISION = "no_decision_recorded"
NOT_VERIFIED = "decision_not_verified"
WITHHELD = "decision_withheld"
CONTESTED = "decision_superseded_or_overridden"
NOT_PLAIN_TEXT = "letter_is_not_plain_text"
OTHER_EPISODE = "not_the_episode_decided"
REASON_MISSING = "recorded_reason_not_in_letter"
NO_AUTHORITY = "no_release_authority"
WOULD_BE_CHANGED = "letter_would_be_changed"
DECISION_CHANGED = "decision_changed_before_release"


_MARKUP = re.compile(r"<[A-Za-z!/?]|&(?:#\w+|[A-Za-z]+);")
# What may stand before a reason on its line: a bullet or a number, and a lead-in that ends in a colon.
_BEFORE = r"^[ \t]*(?:(?:[-*\u2022]|\(?\d{1,2}[.)])[ \t]+)?(?:[^\n:]*[^\n:\d]:[ \t]+)?"


class LetterRefused(Exception):
    """The letter does not match the decision in force. `code` is one of the constants above."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


@dataclass(frozen=True)
class CheckedLetter:
    """What the approver needs to see beside the letter.

    `outcome` is what was decided, in the recorded fields. `governed` is whether the governor was asked about it at all.
    `checks` is what each live lens sealed with the decision, and `disclosed` every finding on the ledger for this
    episode, whichever lens made it and whether or not that attempt was the one recorded. A lens with nothing sealed may
    still have a finding in `disclosed`: read both."""

    decision_hash: str
    letter_sha256: str
    scope: str
    checks: Mapping[str, Any] = field(default_factory=dict)
    outcome: Mapping[str, Any] = field(default_factory=dict)
    governed: bool = False
    disclosed: Sequence[Mapping[str, Any]] = ()


@dataclass(frozen=True)
class LetterResult:
    """`released` is True only when ZTS reports the letter delivered. `state` is ZTS's word for what happened:
    "delivery_unknown" means it may have gone out, so do not send another without asking."""

    released: bool
    state: str
    reason: str
    checked: CheckedLetter
    signature: Dict[str, str] = field(default_factory=dict)


def _states(letter: str, reason: str) -> bool:
    """Whether the letter gives this reason as a line or paragraph of its own. A reason found inside a longer line could
    have been changed by what it touches: "2 late payments" is inside "12 late payments", "$3,150" inside "$3,150,000"."""
    words = reason.split()
    return bool(words) and re.search(
        _BEFORE + r"\s+".join(map(re.escape, words)) + r"[ \t]*[.;]?[ \t]*$", letter, re.MULTILINE) is not None


def check_letter(ledger: Any, episode: Any, letter: str) -> CheckedLetter:
    """Question 1. Raises LetterRefused."""
    found = ledger.decision_in_force(episode.episode_id)
    if found is None:
        raise LetterRefused(NO_DECISION, "nothing is recorded for this episode")
    row, signature = found
    if signature != STATUS_OK:
        raise LetterRefused(NOT_VERIFIED, f"the decision row is not one to act on: its signature is {signature!r}")
    output = row["decision_output"] or {}
    if output.get("approved") is not True:
        raise LetterRefused(WITHHELD, "the recorded decision was withheld, so there is nothing to announce")
    about = ledger.said_about_decision(row["current_hash"], episode.episode_id)
    if about["contested"]:
        raise LetterRefused(CONTESTED, "row " + ", ".join(f"{r['id']} ({r['said']})" for r in about["contested"])
                            + " is against this decision; record a corrected decision and announce that one")
    if output.get(EPISODE_DIGEST_KEY) != episode_digest(episode):
        raise LetterRefused(OTHER_EPISODE, "the episode given is not the one the decision was made on")
    if _MARKUP.search(letter):
        raise LetterRefused(NOT_PLAIN_TEXT, "it holds markup, which can hide text from the person who reads it")
    missing = [i for i, reason in enumerate(episode.outcome_reasons, 1) if not _states(letter, reason)]
    if missing:
        raise LetterRefused(REASON_MISSING, f"recorded reason number {missing} is not in the letter as recorded, on its "
                                            f"own line")
    return CheckedLetter(
        decision_hash=row["current_hash"], letter_sha256=hashlib.sha256(letter.encode("utf-8")).hexdigest(),
        scope=f"sentinel:{row['node']}:{row['current_hash']}", checks=dict(output.get("live_lenses") or {}),
        outcome=dict(episode.actual), governed=output.get("governed") is not False, disclosed=tuple(about["disclosed"]))


def release_letter(ledger: Any, tower: Any, episode: Any, letter: str, identity: Any, release_id: str,
                   approve: Callable[[CheckedLetter, Any], Optional[bytes]]) -> LetterResult:
    """Both questions, then the release, through the tower's own release_sink.

    `tower` is a zts.DeterministicIntegrityTower built with require_enforcer and a release_gate. `identity` is the CNS
    IdentityContext of the sender. `approve` is given the checked letter and the ZTS ReleaseCandidate, and returns a grant
    for exactly that candidate, or None. Raises LetterRefused for question 1; a refusal by ZTS is a LetterResult."""
    from zts.cns import CNSDock
    from zts.release import ReleaseRequest, ReleaseState

    # ZTS builds no tower that requires Enforcer and has no gate to ask it through.
    if getattr(tower, "require_enforcer", False) is not True or getattr(tower, "release_sink", None) is None:
        raise LetterRefused(NO_AUTHORITY, "the ZTS tower must require Enforcer, with a release gate and a release sink")
    checked = check_letter(ledger, episode, letter)
    refused = []

    def grant(candidate: Any) -> Optional[bytes]:
        if candidate.artifact_sha256 != checked.letter_sha256:
            refused.append(WOULD_BE_CHANGED)
            return None
        proof = approve(checked, candidate)
        try:
            same = check_letter(ledger, episode, letter).decision_hash == checked.decision_hash
        except LetterRefused:
            same = False
        if not same:
            refused.append(DECISION_CHANGED)
            return None
        return proof

    result = tower.enforce(letter, release=ReleaseRequest(
        identity=identity, artifact=CNSDock().to_zts_artifact(identity), release_id=release_id, scope=checked.scope,
        proof_provider=grant))
    return LetterResult(
        released=result.released is True and result.release_outcome in ReleaseState.DELIVERED_STATES,
        state=result.release_outcome, reason=refused[0] if refused else result.reason_code, checked=checked,
        signature=dict(result.signature))
