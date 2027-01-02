"""
test_event_coverage -- an event row that no signed decision sealed fails the chain.

An event row names no one, so somebody holding only the restricted database login can add a
false one. The ledger seals the ids and the digests of a decision's events into that decision,
and every checker holds each event row to them: its place, its id and its content.

The database tests need a live Postgres (PG_CONFIG in Tests/conftest.py) whose user may create
databases.
"""

import pathlib
import runpy
import sys

import pytest

import twin_custody as tc
from Tests.test_anchor_guard import _KEY, world  # noqa: F401  (fixture)
from Tests.test_observed_event_layer import _events, _record
from Tests.test_signed_decisions import _rows
from Tests.test_signed_evidence import _insert_as_the_writer
from Tests.test_verdict_receipts import _params
from canonical_fields import RECORDED_EVENT_DIGESTS_KEY, RECORDED_EVENTS_KEY, observed_event_digest
from governance.event_coverage import EventWalk, unlisted_findings
from witness_checks import check_rows


def _decision(row_id, sealed=None, legacy=None):
    return {"id": row_id, "record_kind": "governance_decision",
            "input_data": {"kernel": {"source_events": legacy}} if legacy else {},
            "output": {RECORDED_EVENTS_KEY: sealed} if sealed else {}}


def _event(row_id, event_id="e1"):
    return {"id": row_id, "record_kind": "observed_event", "input_data": {"event_id": event_id}}


_SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "verify_ledger.py"
MARKER = {"id": 1, "record_kind": "evidence_attestation"}
OTHER = {"id": 3, "record_kind": "threshold_adjust"}


@pytest.mark.parametrize("rows,named", [
    ([MARKER, _decision(2, ["e1", "e2"]), _event(3, "e1"), _event(4, "e2")], []),
    ([MARKER, _decision(2, ["e1"]), _event(3, "e1"), _event(4, "false")], [4]),
    ([MARKER, _decision(2), _event(3)], [3]),
    ([MARKER, _decision(2, legacy=["e1"]), _event(3)], [3]),      # the sealed list only, from here on
    ([MARKER, _decision(2, ["e1"]), OTHER, _event(4)], []),       # somebody put a row between them
    ([MARKER, _decision(2), OTHER, _event(4)], [4]),
    ([MARKER, _event(2)], [2]),
    ([_event(1)], [1]),
    ([_decision(1, legacy=["e1"]), _event(2), _event(3, "false")], [3]),
    ([_decision(1), _event(2)], []),                              # an old row that cannot say
    ([_decision(1), _event(2), {**MARKER, "id": 3}, _event(4)], [4]),
    ([MARKER, {"id": 2, "record_kind": "governance_decision", "input_data": None, "output": None},
      {"id": 3, "record_kind": "observed_event", "input_data": None}], [3]),
])
def test_an_event_is_named_unless_the_decision_before_it_lists_it(rows, named):
    assert [row_id for row_id, _ in unlisted_findings(rows)] == named


def _decide(ledger, episode_id="EPX001", events=True):
    events = _events(episode_id) if events else None
    assert ledger.append_decision(_record(episode_id), governance_params=_params(),
                                  observed_events=events)


def _forge_event(run, dbname, event_id):
    last = _rows(run)[-1]
    row = {c: None for c in tc.SHIPPED_COLUMNS}
    body = dict(next(r for r in _rows(run) if r["record_kind"] == "observed_event")["input_data"],
                event_id=event_id)
    row.update(record_kind="observed_event", action_type=body["kind"], node=body["episode_id"],
               input_data=body, previous_hash=last["current_hash"],
               data={"record_kind": "observed_event", "parameter_changed": False})
    row["current_hash"] = tc.recompute_current_hash(row)
    return _insert_as_the_writer(dbname, row)


def _reported(run, ledger):
    """What the ledger's checker names. The customer's must name the same rows, and both fail on the first."""
    result = ledger.verify_chain(mode="full")
    rows = _rows(run)
    failing = tc.verify_rows(rows, _KEY.encode())
    witness = check_rows(rows)
    named = [row_id for row_id, _ in witness["unlisted"]]
    assert (failing and failing[:2]) == ((named[0], "UNATTESTED") if named else None)
    assert result["violations"] == ([f"Entry {failing[0]}: UNATTESTED ({failing[2]})"] if failing else [])
    assert result["unlisted"] == [f"Entry {row_id}: UNLISTED ({detail})"
                                  for row_id, detail in witness["unlisted"]]
    return [row_id for row_id, _ in witness["unlisted"]]


def test_a_decision_seals_the_ids_of_its_events(world):  # noqa: F811
    open_ledger, run, _ = world
    ledger = open_ledger()
    _decide(ledger)
    decision, *events = _rows(run)[-1 - len(_events()):]
    assert decision["decision_output"][RECORDED_EVENTS_KEY] == [
        row["input_data"]["event_id"] for row in events] == [e.event_id for e in _events()]
    assert _reported(run, ledger) == []
    _decide(ledger, "EPX002", events=False)
    assert RECORDED_EVENTS_KEY not in _rows(run)[-1]["decision_output"]


@pytest.mark.parametrize("last_decision_has_events", [True, False])
def test_an_event_added_with_the_login_alone_is_named_by_both_checkers(
        world, last_decision_has_events):  # noqa: F811
    open_ledger, run, _ = world
    ledger = open_ledger()
    _decide(ledger)
    if not last_decision_has_events:
        # its input lists events that were never written: the forger supplies one of them
        _decide(ledger, "EPX002", events=False)
    forged = _forge_event(run, open_ledger.dbname, _events("EPX002")[0].event_id)
    assert _reported(run, ledger) == [forged]
    _decide(ledger, "EPX003")
    assert _reported(run, ledger) == [forged], "it stays named, and real events do not join it"


def test_a_caller_cannot_state_the_list(test_ledger):
    record = _record()
    record.output[RECORDED_EVENTS_KEY] = ["false"]
    with pytest.raises(ValueError, match="recorded_events"):
        test_ledger.append_decision(record, governance_params=_params())


def test_the_audit_prints_an_unlisted_event(world, monkeypatch, capsys):  # noqa: F811
    open_ledger, run, _ = world
    _decide(open_ledger())
    forged = _forge_event(run, open_ledger.dbname, "false")
    monkeypatch.setenv("POSTGRES_DB", open_ledger.dbname)
    monkeypatch.setattr(sys, "argv", ["verify_ledger.py"])
    assert runpy.run_path(str(_SCRIPT))["main"]() == 1
    out = capsys.readouterr().out
    assert f"  ? Entry {forged}: UNLISTED (" in out and f"Entry {forged}: UNATTESTED (" in out


def _sealed(row_id, *bodies):
    return {"id": row_id, "record_kind": "governance_decision", "decision_output": {
        RECORDED_EVENTS_KEY: [b["event_id"] for b in bodies],
        RECORDED_EVENT_DIGESTS_KEY: [observed_event_digest(b) for b in bodies]}}


def _said(row_id, body):
    return {"id": row_id, "record_kind": "observed_event", "input_data": body}


A, B = ({"event_id": e, "fields": {"amount": 1.0}} for e in "AB")
LIE = {**A, "fields": {"amount": 2.0}}
PLAIN = {"id": 9, "record_kind": "threshold_adjust"}
OLD = {"id": 1, "record_kind": "governance_decision", "decision_output": {RECORDED_EVENTS_KEY: ["A"]}}


@pytest.mark.parametrize("rows,named", [
    ([_sealed(1, A, B), _said(2, A), _said(3, B), PLAIN], []),
    ([_sealed(1, A, B), _said(2, A)], []),                         # the rest may be on its way
    ([_sealed(1, A), _said(2, LIE)], [2]),
    ([_sealed(1, A, B), _said(2, B), _said(3, A)], [2, 3]),
    ([_sealed(1, A, B), _said(2, A), PLAIN], [1]),
    ([_sealed(1, A, B), _said(2, A), _sealed(3, B), _said(4, B)], [1]),
    ([_sealed(1, A), _said(2, A), _said(3, B)], [3]),
    ([_sealed(1, A), _said(2, A), PLAIN, _said(3, A)], [3]),       # the same event again
    ([OLD, _said(2, A), _said(3, B)], []),                         # a ledger from before
    ([OLD, _said(2, A), _sealed(3, B), _said(4, B), _said(5, A)], [5]),
    ([{**_sealed(1, A), "decision_output": {RECORDED_EVENTS_KEY: [], RECORDED_EVENT_DIGESTS_KEY: ["x"]}}], [1]),
    ([_sealed(1, A), _said(2, None)], [2]),
])
def test_an_event_holds_in_the_place_and_with_the_content_its_decision_sealed(rows, named):
    walk = EventWalk()
    assert [found[0] for found in map(walk.see, rows) if found] == named
