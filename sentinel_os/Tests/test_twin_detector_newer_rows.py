"""
test_twin_detector_newer_rows -- rows newer than the replica's newest are part of the comparison.

The detector compared only the span of rows the replica already held, so a feed that stopped,
or rows held back at the end of it, read as CLEAN unless the customer supplied its own
submission record. No database: run_detection takes both sides as data.
"""

import json
import sys

import pytest

import twin_detector
from twin_detector import run_detection

NOW, SLA = 10_000.0, 30


def _rows(ids, age=1000.0):
    return [{"id": i, "primary_id": i, "call_sid": f"S-{i}", "previous_hash": f"h{i - 1}",
             "current_hash": f"h{i}", "t": NOW - age, "cassette_snapshot": None} for i in ids]


def _detect(replica, feed, record=(), **kw):
    return run_detection(replica, feed, list(record), SLA, now=NOW, **kw)


def test_a_stopped_feed_is_missing_after_the_sla():
    report = _detect(_rows(range(1, 11)), _rows(range(1, 21)))
    assert report["verdict"] == "FINDINGS"
    assert [m["primary_id"] for m in report["missing"]] == list(range(11, 21))
    assert {m["sub"] for m in report["missing"]} == {"present_on_primary_not_replica"}
    assert report["covered_window"] == {"lo": 1, "hi": 20}
    assert report["beyond_replica"] == {"rows": 10, "first": 11, "last": 20}


def test_rows_still_on_their_way_are_pending_and_clean():
    report = _detect(_rows(range(1, 11)), _rows(range(1, 11)) + _rows([11, 12], age=5))
    assert report["verdict"] == "CLEAN"
    assert [p["primary_id"] for p in report["pending"]] == [11, 12]
    assert report["beyond_replica"]["rows"] == 2


def test_a_replica_that_holds_everything_has_nothing_beyond_it():
    report = _detect(_rows(range(1, 11)), _rows(range(1, 11)))
    assert report["verdict"] == "CLEAN" and report["beyond_replica"] is None


def test_a_replica_that_received_nothing_is_behind_on_everything():
    report = _detect([], _rows([1, 2]))
    assert report["verdict"] == "FINDINGS" and len(report["missing"]) == 2


def test_rows_before_the_replicas_first_are_still_outside():
    report = _detect(_rows(range(5, 11)), _rows(range(1, 11)))
    assert report["verdict"] == "CLEAN" and report["covered_window"]["lo"] == 5


def test_a_submission_on_the_ledger_is_a_shipping_gap_not_a_ghost():
    record = [{"sid": "S-12", "t": NOW - 1000}, {"sid": "S-ghost", "t": NOW - 1000}]
    # once from the default window, once from a window that leaves the row out
    for kw in ({}, {"primary_id_range": (1, 10)}):
        report = _detect(_rows(range(1, 11)), _rows(range(1, 13)), record, **kw)
        named = {m.get("sid"): m["sub"] for m in report["missing"]}
        assert named["S-12"] == "present_on_primary_not_replica"
        assert named["S-ghost"] == "absent_everywhere"


def test_the_command_line_warns_and_still_prints_json(monkeypatch, capsys):
    monkeypatch.setattr(twin_detector, "detect", lambda *a, **k: _detect(
        _rows(range(1, 11)), _rows(range(1, 11)) + _rows([11], age=5)))
    monkeypatch.setattr(sys, "argv", ["twin_detector.py", "--receiver-url", "u",
                                      "--replica-id", "r", "--feed-dsn", "d"])
    with pytest.raises(SystemExit) as done:
        twin_detector.main()
    out, err = capsys.readouterr()
    assert done.value.code == 0 and json.loads(out)["verdict"] == "CLEAN"
    assert "1 row(s) newer than the replica's newest (ids 11..11)" in err
