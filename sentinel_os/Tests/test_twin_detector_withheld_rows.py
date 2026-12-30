"""The operator cannot keep a withheld row from being reported.

A row the primary shows and the replica lacks is PENDING while it is young,
and its age came from the primary's own timestamp, which no hash covers: a
row dated ahead was awaited for good and the verdict stayed CLEAN. A row's
call_sid travels beside the envelope, unhashed, and was all the submission
record was held to: any row relabelled with a dropped job's id answered for
it. No database: run_detection takes both sides as data.
"""

import json
from datetime import datetime, timezone

import pytest

import twin_custody as tc
from twin_detector import run_detection

NOW, SLA = 1_800_000_000.0, 30
OLD = NOW - 1000


class _Key:
    """Opens a slot by handing back the row sealed in it."""
    via = "customer-held-key"

    def __init__(self, rows):
        self.rows = {r["id"]: r for r in rows}

    def open(self, envelope, aad):
        return json.dumps(self.rows[aad["primary_id"]]).encode()


def _chain(*sids):
    rows, previous = [], "genesis"
    for i, sid in enumerate(sids, 1):
        row = {c: None for c in tc.SHIPPED_COLUMNS}
        row.update(id=i, record_kind="legacy", action_type="expected_wait", node="n", reason="r",
                   data={"call_sid": sid} if sid else {}, previous_hash=previous)
        previous = row["current_hash"] = tc.recompute_current_hash(row)
        rows.append(row)
    return rows


def _at(t):
    return str(datetime.fromtimestamp(t, timezone.utc))


def _replica(rows, received=OLD, labels=None):
    return [{"primary_id": r["id"], "call_sid": (labels or {}).get(r["id"], r["data"].get("call_sid")),
             "previous_hash": r["previous_hash"], "current_hash": r["current_hash"],
             "envelope": {}, "received_at": _at(received)} for r in rows]


def _feed(rows, times=None):
    return [{"id": r["id"], "call_sid": r["data"].get("call_sid"), "previous_hash": r["previous_hash"],
             "current_hash": r["current_hash"], "t": (times or {}).get(r["id"], OLD),
             "cassette_snapshot": None} for r in rows]


def _detect(replica, feed, record=(), deep=None):
    return run_detection(replica, feed, [{"sid": s, "t": t} for s, t in record], SLA,
                         decryptor=None if deep is None else _Key(deep), replica_id="R", now=NOW)


def _missing(report):
    return [m.get("primary_id") for m in report["missing"]]


@pytest.mark.parametrize("ahead", [SLA, 3600, 3.15e9, float("inf")])
def test_a_withheld_row_dated_ahead_is_missing(ahead):
    rows = _chain("J1", "J2", "J3")
    # as a hole between rows just received, and as the newest row of all
    for held, gone in (([rows[0], rows[2]], 2), (rows[:2], 3)):
        report = _detect(_replica(held, received=NOW - 1), _feed(rows, {gone: NOW + ahead}))
        assert report["verdict"] == "FINDINGS" and _missing(report) == [gone]


def test_a_clock_a_little_ahead_is_not_a_finding():
    rows = _chain("J1", "J2")
    report = _detect(_replica(rows[:1]), _feed(rows, {2: NOW + SLA - 1}))
    assert report["verdict"] == "CLEAN" and [p["primary_id"] for p in report["pending"]] == [2]


def test_a_hole_is_missing_once_a_later_row_has_been_held_past_the_sla():
    rows = _chain("J1", "J2", "J3")
    held = [rows[0], rows[2]]
    feed = _feed(rows, {2: NOW - 1})        # the primary keeps saying: just written
    report = _detect(_replica(held), feed)
    assert report["verdict"] == "FINDINGS" and _missing(report) == [2]
    # a later row that only just came in may have overtaken it
    report = _detect(_replica(held, received=NOW - 1), feed)
    assert report["verdict"] == "CLEAN" and len(report["pending"]) == 1


def test_a_receiver_clock_that_is_wrong_or_absent_accuses_no_one():
    rows = _chain("J1", "J2", "J3")
    feed = _feed(rows, {2: NOW - 1})
    ahead = _replica([rows[0], rows[2]], received=NOW + 1.5e8)
    unread = [{**e, "received_at": "None"} for e in ahead]
    absent = [{k: v for k, v in e.items() if k != "received_at"} for e in ahead]
    for replica in (ahead, unread, absent):
        assert _detect(replica, feed)["verdict"] == "CLEAN"


def test_a_young_row_does_not_answer_for_an_old_submission():
    rows = _chain("J1", "J2")
    feed = _feed(rows, {2: NOW - 1})
    late = _detect(_replica(rows[:1]), feed, [("J2", OLD)])
    assert late["verdict"] == "FINDINGS"
    assert [(m["sid"], m["sub"]) for m in late["missing"]] == [("J2", "present_on_primary_not_replica")]
    young = _detect(_replica(rows[:1]), feed, [("J2", NOW - 2)])
    assert young["verdict"] == "CLEAN" and len(young["pending"]) == 1


@pytest.mark.parametrize("other", ["HEARTBEAT", None])
def test_a_row_relabelled_with_a_dropped_jobs_id_does_not_answer_for_it(other):
    rows = _chain("J1", other, "J3")                      # J2 never reached the ledger
    record = [("J1", OLD), ("J2", OLD), ("J3", OLD)]
    report = _detect(_replica(rows, labels={2: "J2"}), _feed(rows), record, deep=rows)
    assert report["verdict"] == "FINDINGS"
    assert [(d["primary_id"], d["sub"]) for d in report["diverge"]] == [(2, "call_sid_not_the_rows")]
    assert [(m["sid"], m["sub"]) for m in report["missing"]] == [("J2", "absent_everywhere")]


def test_an_id_only_the_unhashed_column_holds_answers_for_nothing():
    rows = _chain("J1", None, "J3")
    rows[1]["call_sid"] = "J2"                            # set on the primary, before sealing
    replica, feed = _replica(rows, labels={2: "J2"}), _feed(rows)
    feed[1]["call_sid"] = "J2"
    assert _detect(replica, feed, deep=rows)["verdict"] == "CLEAN"
    report = _detect(replica, feed, [("J1", OLD), ("J2", OLD)], deep=rows)
    assert report["verdict"] == "FINDINGS" and [m["sid"] for m in report["missing"]] == ["J2"]


def test_swapped_ids_are_two_findings_and_no_job_is_called_dropped():
    rows = _chain("J1", "J2")
    report = _detect(_replica(rows, labels={1: "J2", 2: "J1"}), _feed(rows),
                     [("J1", OLD), ("J2", OLD)], deep=rows)
    assert len(report["diverge"]) == 2 and report["missing"] == []


def test_honest_ids_and_rows_without_one_match():
    rows = _chain("J1", None, "J3")
    report = _detect(_replica(rows), _feed(rows), [("J1", OLD), ("J3", OLD)], deep=rows)
    assert report["verdict"] == "CLEAN" and report["counts"]["deep_verified"] == 3


def test_the_hashed_id_is_read_from_the_body_each_kind_hashes():
    blank = {c: None for c in tc.SHIPPED_COLUMNS}
    held = {"call_sid": "J1"}
    for kind in ("governance_decision", "recommendation_shadow_run", "recommendation_shadow_score"):
        assert tc.hashed_call_sid({**blank, "record_kind": kind, "input_data": held}) == "J1"
        assert tc.hashed_call_sid({**blank, "record_kind": kind, "call_sid": "J1"}) is None
    assert tc.hashed_call_sid({**blank, "data": held}) == "J1"
    assert tc.hashed_call_sid({**blank, "data": {}, "input_data": held}) is None


def test_a_row_deleted_from_both_sides_breaks_the_chain_without_a_key():
    rows = _chain("J1", "J2", "J3")
    held = [rows[0], rows[2]]
    report = _detect(_replica(held), _feed(held))
    assert report["verdict"] == "FINDINGS" and not report["chain_ok"]
    assert report["chain_breaks"] == [{"at_primary_id": 3, "sub": "replica_linkage_break"}]


def test_a_gap_the_feed_accounts_for_is_not_also_a_break():
    rows = _chain("J1", "J2", "J3")
    report = _detect(_replica([rows[0], rows[2]]), _feed(rows))
    assert report["chain_ok"] and _missing(report) == [2]


def test_an_id_the_database_skipped_is_not_a_break():
    rows = _chain("J1", "J2")
    rows[1]["id"] = 5                                     # a rolled-back insert burns an id
    assert _detect(_replica(rows), _feed(rows), deep=rows)["verdict"] == "CLEAN"


def test_an_absurd_id_does_not_stall_the_check():
    rows = _chain("J1", "J2")
    rows[1]["id"] = 2 ** 62
    assert _detect(_replica(rows), _feed(rows))["chain_ok"]
