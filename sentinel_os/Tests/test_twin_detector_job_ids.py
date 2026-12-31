"""The submission record is held to the job ids the current worker seals.

GovernanceHarness writes a job's id as the decision's episode_id and no
call_sid. The detector looked for call_sid alone, so every job the worker had
recorded read as absent_everywhere, the name for a job dropped before the
ledger. A correction's job has an id of its own that no row holds: it is named
apart, and stays a finding. Requires a live Postgres (Tests/conftest.py).
"""

import json

import pytest

import twin_custody as tc
from Tests.conftest import PG_CONFIG
from Tests.test_anchor_guard import world  # noqa: F401  (fixture)
from Tests.test_signed_decisions import _CONFIG, SERVICE, _rows, _Yes
from cassettes.mortgage_cassette import MortgageCassette
from governance_harness import GovernanceHarness
from sentinel_worker import GovernanceHarnessJobAdapter
from twin_detector import fetch_primary_feed, run_detection
from twin_shipper import _row_sid

SLA = 30
FIXED = "J1.correction." + "a" * 64


class _Key:
    """Opens a slot by handing back the row sealed in it."""
    via = "customer-held-key"

    def __init__(self, rows):
        self.rows = {r["id"]: r for r in rows}

    def open(self, envelope, aad):
        return json.dumps(self.rows[aad["primary_id"]], default=str).encode()


def _payload(episode_id, amount=250000.0, **more):
    return {"episode_id": episode_id, "requested": {"amount": 300000.0},
            "actual": {"amount": amount},
            "outcome_reasons": ["reduced based on updated appraisal value on file"], **more}


@pytest.fixture
def chain(world):  # noqa: F811
    """(rows, feed): J1, its correction and J2, written by the worker's own path and
    read back through the detector's own feed query as the read-only role."""
    open_ledger, run, _ = world
    harness = GovernanceHarness({**_CONFIG, "postgres_db": open_ledger.dbname},
                                MortgageCassette(), decider=_Yes(), service_identity=SERVICE)
    try:
        worker = GovernanceHarnessJobAdapter(harness)
        for payload in (_payload("J1"), _payload("J1", 240000.0, correction=True), _payload("J2")):
            assert worker.process_call(payload)["error"] is None
    finally:
        harness.shutdown()
    feed = fetch_primary_feed(f"host={PG_CONFIG['host']} port={PG_CONFIG['port']} "
                              f"dbname={open_ledger.dbname} user=ledger_reader "
                              f"password=ledger_reader_test_pw")
    return _rows(run), feed


def _replica(rows, labels=None):
    return [{"primary_id": r["id"], "call_sid": (labels or {}).get(r["id"], _row_sid(r)),
             "previous_hash": r["previous_hash"], "current_hash": r["current_hash"],
             "envelope": {}, "received_at": "2001-01-01T00:00:00+00:00"} for r in rows]


def _detect(rows, feed, submitted, deep, held=None, labels=None):
    now = max(p["t"] for p in feed) + 10 * SLA
    return run_detection(_replica(rows if held is None else held, labels), feed,
                         [{"job_id": s, "t": now - 5 * SLA} for s in submitted], SLA,
                         decryptor=_Key(rows) if deep else None, replica_id="R", now=now)


def _found(report):
    return [(m["sid"], m["sub"]) for m in report["missing"]]


def _decision(rows, episode_id):
    return next(r for r in rows if r["record_kind"] == "governance_decision"
                and r["input_data"]["episode_id"] == episode_id)


@pytest.mark.parametrize("deep", [False, True])
def test_a_recorded_job_is_accounted_for_and_a_dropped_one_is_not(chain, deep):
    rows, feed = chain
    report = _detect(rows, feed, ["J1", "J2"], deep)
    assert (report["verdict"], report["missing"], report["diverge"]) == ("CLEAN", [], [])
    report = _detect(rows, feed, ["J1", "J2", "J3"], deep)
    assert report["verdict"] == "FINDINGS" and _found(report) == [("J3", "absent_everywhere")]


@pytest.mark.parametrize("deep", [False, True])
def test_a_job_whose_row_was_withheld_is_named_once_as_withheld(chain, deep):
    rows, feed = chain
    gone = _decision(rows, "J2")
    report = _detect(rows, feed, ["J1", "J2"], deep, held=[r for r in rows if r is not gone])
    assert _found(report) == [("J2", "present_on_primary_not_replica")]


@pytest.mark.parametrize("deep", [False, True])
def test_a_correction_is_a_finding_of_its_own_name(chain, deep):
    rows, feed = chain
    never = "J2.correction." + "b" * 64          # no correction of J2 is on the primary
    report = _detect(rows, feed, ["J1", FIXED, never], deep)
    assert report["verdict"] == "FINDINGS"
    assert _found(report) == [(FIXED, "correction_not_identified"), (never, "absent_everywhere")]


def test_a_correction_or_an_event_does_not_answer_for_the_first_decision(chain):
    rows, _ = chain
    first = _decision(rows, "J1")
    [fix] = [r for r in rows if r["record_kind"] == "governance_decision" and r["replaces_hash"]]
    assert fix["input_data"]["episode_id"] == "J1"
    assert tc.hashed_job_id(first) == "J1" and tc.hashed_job_id(fix) is None
    event = {**{c: None for c in tc.SHIPPED_COLUMNS}, "record_kind": "observed_event",
             "input_data": {"episode_id": "J1"}}
    refused = {**{c: None for c in tc.SHIPPED_COLUMNS}, "data": {"episode_id": "J1"}}
    assert tc.hashed_job_id(event) is None and tc.hashed_job_id(refused) is None


def test_a_decision_relabelled_with_a_dropped_jobs_id_does_not_answer_for_it(chain):
    rows, feed = chain
    relabelled = _decision(rows, "J2")["id"]
    report = _detect(rows, feed, ["J1", "J3"], True, labels={relabelled: "J3"})
    assert [(d["primary_id"], d["sub"]) for d in report["diverge"]] == [
        (relabelled, "call_sid_not_the_rows")]
    assert _found(report) == [("J3", "absent_everywhere")]
