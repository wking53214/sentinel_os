"""Lens floor: a decision that lost its lens says so.

A decision row names the live lenses that screened it (step 2). The floor
is the rule that makes losing one visible: once a node's decisions have been
screened by lens L, a later decision for that node without L is UNSCREENED
unless a removal event for L, naming who removed it, sits between them.

The rule is a pure function (governance/lens_floor.py); the first half of
this file drives it with rows built in memory. The second half is the case
it exists for, on a real ledger: a worker restarted with no regulatory lens
keeps writing decisions that used to be indistinguishable from screened
ones, and verify_chain now names each of them under "unscreened". That is a
report: the chain is intact, so "ok", "violations" and strict mode are what
they were.

Run: pytest Tests/test_lens_floor.py -q
"""
import pytest

from cassettes.mortgage_cassette import MortgageCassette
from episode import make_episode
from governance.lens_floor import UNSCREENED, lens_floor_violations
from governance_harness import GovernanceHarness
from regulatory_cassette_interface import MODE_LIVE, regulatory_cassette_version_of
from regulatory_cassettes.cfpb_reg_b import CFPBRegBLens
from regulatory_deck import RegulatoryDeck

PG_CONFIG = {
    "postgres_host": "localhost", "postgres_port": 5432,
    "postgres_db": "iceberg", "postgres_user": "iceberg",
    "postgres_password": "iceberg", "claude_api_key": None,
}

L1 = "regulatory:lens_one:1.0"
L2 = "regulatory:lens_two:1.0"


def decision(row_id, lenses=None, node="mortgage"):
    output = {"approved": True}
    if lenses is not None:
        output["live_lenses"] = {identity: None for identity in lenses}
    return {"id": row_id, "record_kind": "governance_decision", "node": node,
            "cassette_version": "mortgage:mortgage-v1:1.0.1", "authorized_by": None,
            "output": output}


def removal(row_id, identity, who="auditor:r.chen"):
    return {"id": row_id, "record_kind": "regulatory_cassette_removed", "node": None,
            "cassette_version": identity, "authorized_by": who, "output": None}


def unscreened_ids(rows):
    return [row_id for row_id, _ in lens_floor_violations(rows)]


# --- the rule ----------------------------------------------------------------

def test_a_ledger_that_never_had_a_lens_has_no_floor():
    assert lens_floor_violations([decision(1), decision(2), decision(3, [])]) == []


def test_a_decision_that_lost_its_lens_is_named_with_the_row_that_set_the_floor():
    found = lens_floor_violations([decision(1), decision(2, [L1]), decision(3, [L1]),
                                   decision(4), decision(5, [])])
    assert [row_id for row_id, _ in found] == [4, 5]
    assert L1 in found[0][1] and "since entry 2" in found[0][1]


def test_a_recorded_removal_lowers_the_floor():
    assert unscreened_ids([decision(1, [L1]), removal(2, L1), decision(3)]) == []


@pytest.mark.parametrize("who", [None, "", "   "])
def test_a_removal_that_names_no_one_lowers_nothing(who):
    assert unscreened_ids([decision(1, [L1]), removal(2, L1, who), decision(3)]) == [3]


def test_removing_one_lens_does_not_release_another():
    rows = [decision(1, [L1, L2]), removal(2, L2), decision(3, [L1]), decision(4)]
    assert unscreened_ids(rows) == [4]
    found = lens_floor_violations([decision(1, [L1, L2]), decision(2)])
    assert [row_id for row_id, _ in found] == [2, 2]
    assert L1 in found[0][1] and L2 in found[1][1]


def test_the_floor_is_per_node():
    rows = [decision(1, [L1], node="mortgage"), decision(2, node="ivr"),
            decision(3, node="mortgage")]
    assert unscreened_ids(rows) == [3]


def test_a_removal_releases_every_node_and_the_floor_rises_again():
    rows = [decision(1, [L1], node="mortgage"), decision(2, [L1], node="ivr"),
            removal(3, L1), decision(4, node="mortgage"), decision(5, node="ivr"),
            decision(6, [L1], node="mortgage"), decision(7, node="mortgage"),
            decision(8, node="ivr")]
    assert unscreened_ids(rows) == [7]


def test_a_new_lens_version_does_not_stand_in_for_the_old_one():
    v2 = "regulatory:lens_one:2.0"
    assert unscreened_ids([decision(1, [L1]), decision(2, [v2])]) == [2]
    assert unscreened_ids([decision(1, [L1]), removal(2, L1), decision(3, [v2])]) == []


def test_other_rows_and_unreadable_outputs_name_no_lens():
    rows = [decision(1, [L1]),
            {"id": 2, "record_kind": "regulatory_disclosure", "node": None,
             "cassette_version": L1, "authorized_by": "x", "output": None},
            {"id": 3, "record_kind": "regulatory_cassette_inserted", "node": None,
             "cassette_version": L1, "authorized_by": "x", "output": None},
            dict(decision(4), output=None),
            dict(decision(5), output={"live_lenses": [L1]})]
    assert unscreened_ids(rows) == [4, 5]


# --- on the ledger -----------------------------------------------------------

class StubDecider:
    def safety_check(self, action, details):
        return {"safe": True, "reasoning": "stub: within bounds",
                "model_identity": "stub-model", "cost": None}


def _episode(eid):
    return make_episode(
        eid, "mortgage",
        requested={"granted": True, "amount": 500.0},
        actual={"granted": True, "amount": 350.0},
        outcome_reasons=("credit score 574 is below the 620 minimum "
                         "required for the requested loan amount",),
    )


def _worker(with_lens):
    """One worker boot: a harness, and a deck only when a lens is configured
    (sentinel_worker builds no deck when SENTINEL_REGULATORY_LENS=none)."""
    harness = GovernanceHarness(PG_CONFIG, MortgageCassette())
    harness.decider = StubDecider()
    deck = None
    if with_lens:
        deck = RegulatoryDeck(harness.ledger, default_authorized_by="test:worker")
        deck.insert(CFPBRegBLens(), MODE_LIVE)
        harness.regulatory_deck = deck
    return harness, deck


def _decision_ids(ledger):
    return [row["id"] for row in reversed(ledger.get_decisions(limit=50))]


def test_restart_without_the_lens_is_named_by_the_verifier(test_ledger):
    first, _ = _worker(with_lens=True)
    first.process(_episode("E-1"), issue_count=1)
    first.shutdown()

    restarted, _ = _worker(with_lens=False)
    result = restarted.process(_episode("E-2"), issue_count=1)
    # Nothing on the decision path noticed: this is a check, not a gate.
    assert result["decision_recorded"] is True and result["regulatory_findings"] == []

    report = restarted.ledger.verify_chain(mode="audit")
    unscreened_row = _decision_ids(restarted.ledger)[1]
    identity = regulatory_cassette_version_of(CFPBRegBLens())
    [named] = report["unscreened"]
    assert named.startswith(f"Entry {unscreened_row}: {UNSCREENED} (")
    assert identity in named
    # A report, not a chain violation: the chain is intact and strict
    # verification still passes.
    assert report["ok"] is True and report["violations"] == []
    assert restarted.ledger.verify_chain()["unscreened"] == [named]
    restarted.shutdown()


def test_restart_with_the_lens_reinserted_keeps_the_floor(test_ledger):
    first, _ = _worker(with_lens=True)
    first.process(_episode("E-1"), issue_count=1)
    first.shutdown()
    second, _ = _worker(with_lens=True)
    second.process(_episode("E-2"), issue_count=1)
    assert second.ledger.verify_chain()["unscreened"] == []
    second.shutdown()


def test_a_removal_on_the_record_is_what_releases_the_floor(test_ledger):
    harness, deck = _worker(with_lens=True)
    harness.process(_episode("E-1"), issue_count=1)
    deck.remove(regulatory_cassette_version_of(CFPBRegBLens()), removed_by="auditor:r.chen")
    harness.process(_episode("E-2"), issue_count=1)
    assert harness.ledger.get_decisions(limit=1)[0]["output"]["live_lenses"] == {}
    assert harness.ledger.verify_chain()["unscreened"] == []
    harness.shutdown()


def test_a_ledger_without_lenses_verifies_as_before(test_ledger):
    harness, _ = _worker(with_lens=False)
    harness.process(_episode("E-1"), issue_count=1)
    harness.process(_episode("E-2"), issue_count=1)
    report = harness.ledger.verify_chain()
    assert report["ok"] is True and report["violations"] == []
    assert report["unscreened"] == []
    harness.shutdown()
