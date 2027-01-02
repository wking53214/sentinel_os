"""Action custody lens: keep every governed action on the record, and refuse one that is not provable.

Not a regulation. It uses the lens slot because that is where a deployment says
"write a row for every case, not only the ones that went to the governor"
(RECORDS_EVERY_DECISION, read by RegulatoryDeck.records_every_decision). Without
it GovernanceHarness records only cases at or over the governance trigger, so a
clean action would be acknowledged to the sender and kept nowhere.

It goes with cassettes/governed_action_cassette.py, which names it as its
default lens. Two checks, both blocking: a blocked case is recorded as not
approved, with the finding, and waits for a person.

  stated_expectation       the submission says what should have happened, in the
                           cassette's vocabulary. An empty or unknown
                           expectation has nothing to be compared with, and
                           would otherwise read as a clean match.
  independent_observation  an effect reported as applied must come from an
                           event stamped verified. The acting system's own
                           word, or an estimate, is not proof that it happened.

What the second check cannot do: the stamp is written by whoever submits. It
shows that the sender claims an independent source, not that the source is
independent. See docs/action_custody_v1.md.
"""
from __future__ import annotations

from typing import Any, Dict, List, Tuple

from cassettes.governed_action_cassette import expectation_problem
from event_v1 import PROVENANCE_ATTRIBUTE, PROVENANCE_VERIFIED
from regulatory_cassette_interface import (
    ACTION_BLOCK, MODE_LIVE, DecisionMaterial, RegulatoryCassette,
    RegulatoryCassetteConfig, RegulatoryFinding,
)

CHECK_STATED_EXPECTATION = "stated_expectation"
CHECK_INDEPENDENT_OBSERVATION = "independent_observation"
_RULE = "Internal custody rule for governed actions (not a regulation)"


class ActionCustodyLens(RegulatoryCassette):
    MODES = (MODE_LIVE,)
    RECORDS_EVERY_DECISION = True

    def get_config(self) -> RegulatoryCassetteConfig:
        return RegulatoryCassetteConfig(
            name="action-custody",
            # 1.0.0 -> 1.0.1: governance_decider.py changed (the whole governor call has
            # one time limit, and an answer the ledger cannot store is a refused
            # answer), so the code hash moved. This cassette's own behaviour is
            # UNCHANGED.
            # 1.0.1 -> 1.0.2: governance_harness.py changed (a rule set with a label that is
            # not text is refused at start and at swap), so the code hash moved. This
            # cassette's own behaviour is UNCHANGED.
            version="1.0.2",
            description="Records every governed action; refuses one that cannot be checked",
            regulation=_RULE,
            authority="The deploying organization",
        )

    def get_checks(self) -> Tuple[str, ...]:
        return (CHECK_STATED_EXPECTATION, CHECK_INDEPENDENT_OBSERVATION)

    def get_profile(self) -> Dict[str, Any]:
        return {"blocks_on": sorted(self.get_checks()), "records_every_decision": True}

    def review(self, material: DecisionMaterial) -> List[RegulatoryFinding]:
        findings: List[RegulatoryFinding] = []

        def block(check: str, classification: str, evidence: Dict[str, Any]) -> None:
            findings.append(RegulatoryFinding(
                check=check, subject_id=material.subject_id, regulation=_RULE,
                action=ACTION_BLOCK, classification=classification, score=0.0,
                evidence=evidence))

        problem = expectation_problem(material.requested)
        if problem is not None:
            block(CHECK_STATED_EXPECTATION, "expectation_not_usable", {"problem": problem})
        stamps = material.input_fields.get(PROVENANCE_ATTRIBUTE) or {}
        if material.outcome.get("effect") == "applied" \
                and stamps.get("effect") != PROVENANCE_VERIFIED:
            block(CHECK_INDEPENDENT_OBSERVATION, "effect_not_independently_observed",
                  {"stamp": stamps.get("effect")})
        return findings

    def validate(self) -> bool:
        return self.RECORDS_EVERY_DECISION is True
