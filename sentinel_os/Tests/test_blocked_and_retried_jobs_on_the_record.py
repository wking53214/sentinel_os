"""
test_blocked_and_retried_jobs_on_the_record -- what a lens block and a retry leave on the chain.

A live lens that blocked an episode left its findings and no decision row, so the job was
acknowledged with no decision on the chain and the same case id sent again with other content
looked new. And every retry of a job wrote its findings again.

Requires a live Postgres (PG_CONFIG in Tests/conftest.py) whose user may create databases.
"""

import pytest

from Tests.test_anchor_guard import world  # noqa: F401  (fixture)
from Tests.test_signed_decisions import _CONFIG, SERVICE, _rows, _Yes
from cassettes.mortgage_cassette import MortgageCassette
from governance.ledger_postgres import PostgreSQLLedger
from governance_harness import GovernanceHarness
from regulatory_cassette_interface import (ACTION_BLOCK, ACTION_FLAG, MODE_LIVE,
                                           RegulatoryFinding)
from regulatory_cassettes.cfpb_reg_b import CFPBRegBLens
from regulatory_deck import RegulatoryDeck
from sentinel_worker import EPISODE_CONFLICT, GovernanceHarnessJobAdapter

SUBJECT = "B-1"


def _lens(action):
    class _Lens(CFPBRegBLens):
        def review(self, material):
            return [RegulatoryFinding(check="test_check", subject_id=SUBJECT, regulation="R",
                                      action=action, classification="test", score=0.5, evidence={"n": 1})]
    return _Lens()


@pytest.fixture
def adapter(world):  # noqa: F811
    open_ledger, _, _ = world
    opened = []

    def start(action):
        harness = GovernanceHarness({**_CONFIG, "postgres_db": open_ledger.dbname},
                                    MortgageCassette(), decider=_Yes(), service_identity=SERVICE)
        opened.append(harness)
        harness.regulatory_deck = RegulatoryDeck(harness.ledger, default_authorized_by=SERVICE)
        harness.regulatory_deck.insert(_lens(action), MODE_LIVE, inserted_by=SERVICE)
        return GovernanceHarnessJobAdapter(harness)
    yield start
    for harness in opened:
        harness.shutdown()


def _payload(amount=250000.0):
    return {"episode_id": SUBJECT, "requested": {"amount": 300000.0}, "actual": {"amount": amount},
            "outcome_reasons": ["reduced based on updated appraisal value on file"]}


def _of(run, kind):
    return [r for r in _rows(run) if r["record_kind"] == kind]


def test_a_blocked_decision_is_a_refusal_on_the_chain(world, adapter):  # noqa: F811
    _, run, _ = world
    worker = adapter(ACTION_BLOCK)
    result = worker.process_call(_payload())
    assert result["governance_blocked"] and not result["ledger_write_failed"]
    decisions = _of(run, "governance_decision")
    assert len(decisions) == 1
    row = decisions[0]
    assert row["decision_output"]["approved"] is False
    assert row["decision_output"]["gate"]["outcome"] != "pass"
    assert row["reason"].startswith("regulatory_block: lens ")
    assert len(row["decision_output"]["live_lenses"]) == 1
    assert row["outcome_obligation"] and row["authorized_by"] == SERVICE
    assert _of(run, "regulatory_disclosure")[0]["id"] < row["id"]
    assert worker.harness.ledger.verify_chain()["ok"]

    assert worker.process_call(_payload())["error"] == "duplicate_sid"
    assert worker.process_call(_payload(amount=1.0))["error"] == EPISODE_CONFLICT


def test_a_blocked_case_is_decided_after_review_as_a_correction(world, adapter):  # noqa: F811
    """The way back from a block: the reviewed case, sent as a correction of the refusal."""
    _, run, _ = world
    worker = adapter(ACTION_BLOCK)
    worker.process_call(_payload())
    refused = _of(run, "governance_decision")[0]
    worker.harness.regulatory_deck = None      # the reviewed case no longer blocks
    again = {**_payload(), "attributes": {"review": "signed"}}
    assert worker.process_call(again)["error"] == EPISODE_CONFLICT
    assert worker.process_call({**again, "correction": True})["error"] is None
    decided = _of(run, "governance_decision")[1]
    assert decided["decision_output"]["approved"] is True
    assert refused["current_hash"] in str(dict(decided))


def test_a_block_whose_row_cannot_be_written_is_not_acknowledged(world, adapter, monkeypatch):  # noqa: F811
    _, run, _ = world
    worker = adapter(ACTION_BLOCK)
    monkeypatch.setattr(PostgreSQLLedger, "append_decision", _down)
    assert worker.process_call(_payload())["ledger_write_failed"] is True
    assert len(_of(run, "regulatory_disclosure")) == 1 and not _of(run, "governance_decision")


def _down(*args, **kwargs):
    raise OSError("database went away")


def test_a_retried_job_records_its_finding_once(world, adapter, monkeypatch):  # noqa: F811
    _, run, _ = world
    worker = adapter(ACTION_FLAG)
    with monkeypatch.context() as broken:
        broken.setattr(PostgreSQLLedger, "append_decision", _down)
        assert worker.process_call(_payload())["ledger_write_failed"] is True
        assert worker.process_call(_payload())["ledger_write_failed"] is True
    assert worker.process_call(_payload())["error"] is None
    assert len(_of(run, "regulatory_disclosure")) == 1
    assert len(_of(run, "governance_decision")) == 1
    assert worker.harness.ledger.verify_chain()["ok"]


@pytest.mark.parametrize("change", [
    {"subject_id": "B-2"}, {"check": "other"}, {"action": "block"},
    {"cassette_version": "regulatory:other:1"}, {"regulation": "Other"}, {"finding": {"n": 2}}])
def test_a_finding_that_differs_in_anything_is_its_own_row(world, change):  # noqa: F811
    open_ledger, run, _ = world
    ledger = open_ledger()
    first = dict(cassette_version="regulatory:lens:1", regulation="R", check="c", action="flag",
                 subject_id="B-1", finding={"n": 1}, authorized_by=SERVICE)
    made = ledger.record_regulatory_disclosure(**first)
    again = ledger.record_regulatory_disclosure(**first)
    assert (made["status"], again["status"]) == ("created", "already_recorded")
    assert again["current_hash"] == made["current_hash"]
    assert ledger.record_regulatory_disclosure(**{**first, **change})["status"] == "created"
    assert len(_of(run, "regulatory_disclosure")) == 2
