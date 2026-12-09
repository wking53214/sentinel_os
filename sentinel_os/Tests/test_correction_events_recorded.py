"""Step 93: a declared correction that re-sends an event id already on the
chain is refused before the write (correction_events_recorded, dead-lettered),
instead of failing the unique event index and being retried. With new event
ids it is recorded.

Run: pytest Tests/test_correction_events_recorded.py -q
"""
from sentinel_worker import CORRECTION_EVENTS_RECORDED, CORRECTION_KEY
from Tests.test_binding_precedent_first_light import _chain, _decisions
from Tests.test_episode_conflict import _adapter


def _with_events(eid, granted, event_id, correction=False):
    payload = {"episode_id": eid, "requested": {"amount": 300000.0},
               "outcome_reasons": ["appraised value came in below contract price"],
               "events": [{"event_id": event_id, "episode_id": eid, "domain": "mortgage",
                           "kind": "decision_observed", "occurred_at": 1000.0,
                           "observed_at": 1001.0, "source": "loan_system",
                           "provenance": "verified", "fields": {"amount": granted}}]}
    if correction:
        payload[CORRECTION_KEY] = True
    return payload


def test_a_correction_reusing_a_recorded_event_id_is_refused_up_front(test_ledger):
    adapter = _adapter()
    try:
        assert adapter.process_call(_with_events("EV-1", 250000.0, "EV-1:d"))["error"] is None
        result = adapter.process_call(_with_events("EV-1", 200000.0, "EV-1:d", correction=True))
        assert result["error"] == CORRECTION_EVENTS_RECORDED
        assert "EV-1:d" in result["detail"]
        assert not result.get("ledger_write_failed")
        assert len(_decisions(_chain())) == 1
        assert adapter.harness.ledger.verify_chain()["ok"] is True
    finally:
        adapter.shutdown()


def test_a_correction_with_new_event_ids_is_recorded(test_ledger):
    adapter = _adapter()
    try:
        adapter.process_call(_with_events("EV-2", 250000.0, "EV-2:d"))
        result = adapter.process_call(_with_events("EV-2", 200000.0, "EV-2:d2", correction=True))
        assert result["error"] is None
        first, second = _decisions(_chain())
        assert second["replaces_hash"] == first["current_hash"]
    finally:
        adapter.shutdown()


def test_a_redelivered_correction_is_still_a_duplicate(test_ledger):
    adapter = _adapter()
    try:
        adapter.process_call(_with_events("EV-3", 250000.0, "EV-3:d"))
        corrected = _with_events("EV-3", 200000.0, "EV-3:d2", correction=True)
        assert adapter.process_call(corrected)["error"] is None
        assert adapter.process_call(corrected)["error"] == "duplicate_sid"
        assert len(_decisions(_chain())) == 2
    finally:
        adapter.shutdown()


def test_step_99_a_late_redelivery_of_an_earlier_correction_is_a_duplicate(test_ledger):
    adapter = _adapter()
    try:
        adapter.process_call(_with_events("EV-4", 250000.0, "EV-4:a"))
        b = _with_events("EV-4", 200000.0, "EV-4:b", correction=True)
        assert adapter.process_call(b)["error"] is None
        c = _with_events("EV-4", 150000.0, "EV-4:c", correction=True)
        assert adapter.process_call(c)["error"] is None
        # B's job comes back after C (its worker died before the ack)
        assert adapter.process_call(b)["error"] == "duplicate_sid"
        decisions = _decisions(_chain())
        assert len(decisions) == 3
        # a correction back to B's amount under new event ids is recorded
        back = _with_events("EV-4", 200000.0, "EV-4:b2", correction=True)
        assert adapter.process_call(back)["error"] is None
        assert _decisions(_chain())[-1]["replaces_hash"] == decisions[-1]["current_hash"]
    finally:
        adapter.shutdown()
