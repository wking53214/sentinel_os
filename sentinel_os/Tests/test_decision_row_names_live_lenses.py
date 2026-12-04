"""A governed decision row names the live lenses that screened it.

Before this, nothing on a decision row said which regulatory lenses had
reviewed it. A worker restarted with no lens wrote rows that looked the same
as screened ones. The row now carries, inside its hashed `output` mapping,
`live_lenses`: lens identity -> the entry that lens asked to have sealed with
the decision (None for a lens that offers none).

Proved here, on a real ledger:
  - no deck: the row is exactly what it was (no `live_lenses` key);
  - a deck with a live lens: the row names it;
  - a deck with no live lens: the row says so, with an empty mapping;
  - a lens that offers annotate(): its entry is sealed in the row, is covered
    by the row hash, and is what the next decision reads back as precedent;
  - RegulatoryDeck.judge returns the same mapping it hands the harness.

Run: pytest Tests/test_decision_row_names_live_lenses.py -q
"""
import pytest

from cassettes.mortgage_cassette import MortgageCassette
from episode import make_episode
from governance_harness import GovernanceHarness
from regulatory_cassette_interface import (
    MODE_LIVE,
    MODE_OBSERVER,
    regulatory_cassette_version_of,
)
from regulatory_cassettes import binding_precedent as bp
from regulatory_cassettes.binding_precedent import BindingPrecedentLens
from regulatory_cassettes.cfpb_reg_b import CFPBRegBLens
from regulatory_deck import RegulatoryDeck

PG_CONFIG = {
    "postgres_host": "localhost", "postgres_port": 5432,
    "postgres_db": "iceberg", "postgres_user": "iceberg",
    "postgres_password": "iceberg", "claude_api_key": None,
}

PROFILE = {
    "factors": {
        "credit_score": {"direction": "higher", "bands": [620, 660, 700, 740]},
        "dti": {"direction": "lower", "bands": [28, 36, 43]},
    },
    "outcome_field": "decision",
    "favourable_values": ["approve"],
    "adverse_values": ["deny"],
    "on_break": "flag",
    "review_field": "precedent_review",
    "break_reasons": ["fraud_indicator"],
    "exception_reasons": ["policy_bar_lowered"],
    "bar_moving_reasons": ["policy_bar_lowered"],
    "pool_limit": 1000,
    "cited_precedents": 5,
    "counterparty_id": "acme_lending",
}


class StubDecider:
    def safety_check(self, action, details):
        return {"safe": True, "reasoning": "stub: within bounds",
                "model_identity": "stub-model", "cost": None}


def _episode(eid, decision="approve", credit_score=680, dti=34):
    return make_episode(
        eid, "mortgage",
        requested={"decision": "approve"},
        actual={"decision": decision},
        outcome_reasons=("credit score and debt-to-income ratio against the "
                         "published underwriting bands",),
        attributes={"credit_score": credit_score, "dti": dti},
    )


@pytest.fixture
def harness(test_ledger):
    built = GovernanceHarness(PG_CONFIG, MortgageCassette())
    built.decider = StubDecider()
    yield built
    built.shutdown()


def _precedent_lens(ledger):
    return BindingPrecedentLens(
        name="mortgage_precedent", version="1.0", profile=PROFILE,
        precedent_source=bp.ledger_rows_source(ledger),
        regulation="ECOA / Regulation B (consistency of treatment)",
        authority="test")


def _last_output(harness):
    return harness.ledger.get_decisions(limit=1)[0]["output"]


def test_without_a_deck_the_row_is_what_it_was(harness):
    result = harness.process(_episode("E-nodeck"), issue_count=1)
    assert result["decision_recorded"] is True
    output = _last_output(harness)
    assert output["approved"] is True
    assert "live_lenses" not in output


def test_row_names_the_live_lens_that_screened_it(harness):
    deck = RegulatoryDeck(harness.ledger, default_authorized_by="test:lenses")
    deck.insert(CFPBRegBLens(), MODE_LIVE)
    harness.regulatory_deck = deck
    harness.process(_episode("E-cfpb"), issue_count=1)
    identity = regulatory_cassette_version_of(CFPBRegBLens())
    assert _last_output(harness)["live_lenses"] == {identity: None}


def test_a_deck_with_no_live_lens_says_so(harness):
    deck = RegulatoryDeck(harness.ledger, default_authorized_by="test:lenses")
    deck.insert(CFPBRegBLens(), MODE_OBSERVER)
    harness.regulatory_deck = deck
    harness.process(_episode("E-observer"), issue_count=1)
    assert _last_output(harness)["live_lenses"] == {}


def test_judge_returns_the_mapping_the_row_carries(harness):
    deck = RegulatoryDeck(harness.ledger, default_authorized_by="test:lenses")
    lens = _precedent_lens(harness.ledger)
    deck.insert(CFPBRegBLens(), MODE_LIVE)
    deck.insert(lens, MODE_LIVE)
    governed = deck.judge(harness.cassette, _episode("E-judge"))
    assert set(governed.annotations) == {
        regulatory_cassette_version_of(CFPBRegBLens()), lens.identity}
    assert governed.annotations[lens.identity]["status"] == bp.STATUS_CONSISTENT


def test_lens_entry_is_sealed_in_the_row_and_read_back_as_precedent(harness):
    deck = RegulatoryDeck(harness.ledger, default_authorized_by="test:lenses")
    lens = _precedent_lens(harness.ledger)
    deck.insert(lens, MODE_LIVE)
    harness.regulatory_deck = deck

    harness.process(_episode("E-first", "approve", credit_score=680, dti=34), issue_count=1)
    first = harness.ledger.get_decisions(limit=1)[0]
    entry = first["output"]["live_lenses"][lens.identity]
    assert entry == {"bands": {"credit_score": 2, "dti": 1}, "outcome": bp.OUTCOME_FAVOURABLE,
                     "pool_size": 0, "against": [], "against_count": 0,
                     "status": bp.STATUS_CONSISTENT, "binding": True}

    # A stronger applicant denied: the second row cites the first by its hash.
    result = harness.process(_episode("E-second", "deny", credit_score=760, dti=20),
                             issue_count=1)
    second = harness.ledger.get_decisions(limit=1)[0]["output"]["live_lenses"][lens.identity]
    assert second["status"] == bp.STATUS_BREAK_UNEXPLAINED
    assert second["against"] == [first["current_hash"]]
    assert second["pool_size"] == 1
    [finding] = result["regulatory_findings"]
    assert finding["classification"] == "precedent_break_unexplained"
    assert finding["action"] == "flag"

    # The entries are inside the row hash: the chain verifies as written.
    assert harness.ledger.verify_chain()["ok"] is True
    rows = list(reversed(harness.ledger.get_decisions(limit=10)))
    assert bp.recheck_rows(rows, lens.identity, PROFILE) == {
        "ok": True, "checked": 2, "mismatches": []}
