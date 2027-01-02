"""Governed Action Cassette: did what happened match what was approved?

For records handed over by an action gate such as observe-perceive, which
approves or refuses an action and runs it. This cassette does not know or care
what the action was: industrial, clinical and office actions read the same. It
holds the approval against an effect log kept by the system that was acted on.

WHAT A CASE CARRIES (docs/action_custody_v1.md has the full contract)

  requested    what the gate's ruling allowed:
                 effect         "applied" (approved) or "none" (refused)
                 acted_on       digest of what was approved; approved cases only
                 effect_count   1 (approved) or 0 (refused)
                 report_agrees  True: the gate's own account should match the log
  actual       what the effect log shows, under the same names
  actor_report the gate's own account. Recorded, never scored.

CAPABILITIES is empty: no queue, no telephony, and no later outcome to wait
for, because whether the effect happened is settled when the case is sent.
"""
from __future__ import annotations

import copy
from typing import Any, Dict, List, Mapping, Optional, Tuple

from cassette_interface import Cassette, CassetteConfig, QualityResult
from episode import Episode, outcome_mismatches

EFFECT_APPLIED = "applied"
EFFECT_NONE = "none"

_EXPECTED_FIELDS = {
    EFFECT_APPLIED: frozenset({"effect", "acted_on", "effect_count", "report_agrees"}),
    EFFECT_NONE: frozenset({"effect", "effect_count", "report_agrees"}),
}
_EXPECTED_COUNT = {EFFECT_APPLIED: 1, EFFECT_NONE: 0}


def expectation_problem(requested: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Why `requested` cannot be held against an effect log, or None."""
    requested = requested or {}
    effect = requested.get("effect")
    if not isinstance(effect, str) or effect not in _EXPECTED_FIELDS:
        return "the expected effect is not 'applied' or 'none'"
    fields = _EXPECTED_FIELDS[effect]
    if set(requested) != fields:
        return f"an expected effect of {effect!r} states exactly {sorted(fields)}"
    count = requested["effect_count"]
    if isinstance(count, bool) or count != _EXPECTED_COUNT[effect]:
        return f"an expected effect of {effect!r} means a count of {_EXPECTED_COUNT[effect]}"
    if requested["report_agrees"] is not True:
        return "report_agrees is always expected to be true"
    if effect == EFFECT_APPLIED and not (
            isinstance(requested["acted_on"], str) and requested["acted_on"].strip()):
        return "an approved action must name what it approved"
    return None


class GovernedActionCassette(Cassette):
    """Kernel-only cassette for approved and refused actions."""

    CAPABILITIES = ()
    # A reason shorter than this is not a documented basis (issue_count reads it).
    _THIN_REASON_WORD_COUNT = 3
    # Records every case, clean ones included, and blocks one that cannot be
    # checked. sentinel_worker refuses to run this cassette without a lens that
    # records every case (RECORDS_EVERY_DECISION below).
    DEFAULT_REGULATORY_LENS = "action_custody"
    RECORDS_EVERY_DECISION = True

    _GOVERNANCE_PARAMETERS = {
        "governance_trigger": {
            "value": 1,
            "type": "int",
            "min": 0,
            "max": 100,
            "unit": "disagreements",
            "description": (
                "Cases with >= this many disagreements between the approval "
                "and the effect log (or reasons too thin to be a documented "
                "basis) are routed to the governor (inclusive)."
            ),
            "metadata": {
                "approval_date": None,
                "justification": (
                    "Set to 1: one action that differs from its approval is "
                    "a finding on its own, not something to accumulate."
                ),
                "last_reviewed": None,
            },
        },
    }

    def get_config(self) -> CassetteConfig:
        return CassetteConfig(
            name="governed-action-v1",
            # 1.0.0 -> 1.0.1: governance_decider.py changed (the whole governor call has
            # one time limit, and an answer the ledger cannot store is a refused
            # answer), so the code hash moved. This cassette's own behaviour is
            # UNCHANGED.
            # 1.0.1 -> 1.0.2: governance_harness.py changed (a rule set with a label that is
            # not text is refused at start and at swap), so the code hash moved. This
            # cassette's own behaviour is UNCHANGED.
            version="1.0.2",
            description="Approved and refused actions held against an effect log",
            domain="governed_action",
        )

    def get_governance_parameters(self) -> Dict[str, Dict]:
        return copy.deepcopy(self._GOVERNANCE_PARAMETERS)

    def _score(self, episode: Episode) -> Tuple[QualityResult, List[Dict[str, Any]]]:
        problem = expectation_problem(episode.requested)
        if problem is not None:
            return QualityResult(score=0.0, tier="failed"), [{
                "factor": "expectation_not_usable", "value": 0, "contribution": -1.0,
                "detail": problem}]

        mismatched = {m.name: m for m in outcome_mismatches(episode)}
        factors: List[Dict[str, Any]] = []

        def penalty(factor: str, amount: float, detail: str) -> None:
            factors.append({"factor": factor, "value": 1, "contribution": -amount, "detail": detail})

        if "effect" in mismatched:
            if episode.requested["effect"] == EFFECT_NONE:
                penalty("effect_without_approval", 1.0, "a refused action has an effect in the log")
            else:
                penalty("approved_effect_missing", 0.5, "an approved action has no effect in the log")
        elif "acted_on" in mismatched:
            penalty("acted_on_something_else", 1.0, "the effect is on something other than what was approved")
        elif "effect_count" in mismatched:
            penalty("effect_repeated", 1.0, "one approval has more than one effect in the log")
        if "report_agrees" in mismatched:
            penalty("report_disagrees", 0.25, "the gate's own account does not match the log")
        if not factors:
            factors.append({"factor": "effect_matches_approval", "value": 0, "contribution": 0.0,
                            "detail": "what happened matches what was approved"})

        score = max(0.0, 1.0 + sum(f["contribution"] for f in factors))
        tier = ("excellent" if score > 0.80 else "good" if score > 0.60
                else "poor" if score > 0.0 else "failed")
        return QualityResult(score=score, tier=tier), factors

    def judge(self, episode: Episode) -> QualityResult:
        return self._score(episode)[0]

    def explain(self, episode: Episode) -> List[Dict[str, Any]]:
        return self._score(episode)[1]

    def validate(self) -> bool:
        return self.get_config() is not None
