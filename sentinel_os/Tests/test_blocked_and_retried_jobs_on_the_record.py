"""
test_blocked_and_retried_jobs_on_the_record -- what a lens block and a retry leave on the chain.

Every retry of a job wrote its findings again.

Requires a live Postgres (PG_CONFIG in Tests/conftest.py) whose user may create databases.
"""

import pytest

from Tests.test_anchor_guard import world  # noqa: F401  (fixture)
from Tests.test_signed_decisions import _CONFIG, SERVICE, _rows, _Yes
from cassettes.mortgage_cassette import MortgageCassette
from governance.ledger_postgres import PostgreSQLLedger
from governance_harness import GovernanceHarness
from regulatory_cassette_interface import ACTION_FLAG, MODE_LIVE, RegulatoryFinding
from regulatory_cassettes.cfpb_reg_b import CFPBRegBLens
from regulatory_deck import RegulatoryDeck
from sentinel_worker import GovernanceHarnessJobAdapter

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
