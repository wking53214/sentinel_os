"""Two workers racing for one episode: the ledger, not the pre-check, decides.

The worker's episode_decision_exists() pre-check runs outside the ledger's
write lock, so two workers can both pass it. These tests force that: each
worker is held at the end of its pre-check until the other has also passed
it, then both write. Exactly one write may land; the other is refused under
the lock, leaves a note on the chain, and is then judged by the normal path
(duplicate, conflict, or a correction of the winner).

Run: pytest Tests/test_episode_uniqueness_race.py -q
"""
import json
import threading

import psycopg2
import psycopg2.errors
import pytest

import twin_custody as tc
from governance.ledger_postgres import BLOCKED_ATTEMPT_ACTION
from sentinel_worker import CORRECTION_KEY, EPISODE_CONFLICT
from Tests.conftest import PG_CONFIG as RAW_PG_CONFIG
from Tests.test_binding_precedent_first_light import _chain, _decisions
from Tests.test_episode_conflict import _adapter, _cut


def _corrected(eid, granted):
    return dict(_cut(eid, granted=granted), **{CORRECTION_KEY: True})


def _notes(rows=None):
    return [r for r in (rows or _chain()) if r["action_type"] == BLOCKED_ATTEMPT_ACTION]


def _hold_first_call(ledger, method_name, barrier):
    """Make `ledger.<method_name>` wait at `barrier` after its first real call,
    so two workers both finish that step before either goes on to write."""
    real = getattr(ledger, method_name)
    seen = []

    def held(*args, **kwargs):
        value = real(*args, **kwargs)
        if not seen:
            seen.append(True)
            barrier.wait(timeout=15)
        return value
    setattr(ledger, method_name, held)


def _race(first, second, payload_a, payload_b, hold):
    barrier = threading.Barrier(2)
    for adapter in (first, second):
        _hold_first_call(adapter.harness.ledger, hold, barrier)
    out = {}

    def run(name, adapter, payload):
        out[name] = adapter.process_call(payload)
    threads = [threading.Thread(target=run, args=("a", first, payload_a)),
               threading.Thread(target=run, args=("b", second, payload_b))]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not any(t.is_alive() for t in threads), "a worker hung"
    return out["a"], out["b"]


def test_two_workers_on_one_new_episode_record_one_decision_and_a_note(test_ledger):
    first, second = _adapter(), _adapter()
    try:
        a, b = _race(first, second, _cut("R-1"), _cut("R-1"), "episode_decision_exists")
        assert sorted(str(r["error"]) for r in (a, b)) == ["None", "duplicate_sid"]
        [decision] = _decisions(_chain())
        [note] = _notes()
        assert note["data"]["blocked_as"] == "duplicate_original"
        assert note["data"]["episode_id"] == "R-1"
        assert note["data"]["existing_decision_hash"] == decision["current_hash"]
        assert first.harness.ledger.verify_chain()["ok"] is True
        # the witness recomputes the note exactly as the writer hashed it
        assert tc.recompute_current_hash(note) == note["current_hash"]
    finally:
        first.shutdown()
        second.shutdown()


def test_a_racing_resubmission_with_other_content_is_a_conflict_not_a_duplicate(test_ledger):
    first, second = _adapter(), _adapter()
    try:
        a, b = _race(first, second, _cut("R-2"), _cut("R-2", granted=200000.0),
                     "episode_decision_exists")
        assert sorted(str(r["error"]) for r in (a, b)) == sorted(["None", EPISODE_CONFLICT])
        assert len(_decisions(_chain())) == 1
        assert len(_notes()) == 1
    finally:
        first.shutdown()
        second.shutdown()


def test_two_simultaneous_corrections_never_replace_the_same_decision(test_ledger):
    first, second = _adapter(), _adapter()
    try:
        assert first.process_call(_cut("R-3"))["error"] is None
        a, b = _race(first, second, _corrected("R-3", 200000.0), _corrected("R-3", 150000.0),
                     "latest_episode_decision_hash")
        assert a["error"] is None and b["error"] is None
        original, middle, last = _decisions(_chain())
        assert original["replaces_hash"] is None
        assert middle["replaces_hash"] == original["current_hash"]
        # the loser was judged again against the winner and recorded after it
        assert last["replaces_hash"] == middle["current_hash"]
        replaced = [d["replaces_hash"] for d in (middle, last)]
        assert len(set(replaced)) == len(replaced)
        [note] = _notes()
        assert note["data"]["blocked_as"] == "already_replaced"
        assert note["data"]["existing_decision_hash"] == middle["current_hash"]
        assert first.harness.ledger.verify_chain()["ok"] is True
    finally:
        first.shutdown()
        second.shutdown()


def test_refusals_do_not_count_against_the_ledger_circuit_breaker(test_ledger):
    adapter = _adapter()
    try:
        ledger = adapter.harness.ledger
        real = ledger.episode_decision_exists
        for i in range(6):                       # breaker trips at 3 failures
            eid = f"R-4-{i}"
            assert adapter.process_call(_cut(eid))["error"] is None
            calls = []

            def stale(episode_id, calls=calls):  # a pre-check that misses once
                calls.append(episode_id)
                return False if len(calls) == 1 else real(episode_id)
            ledger.episode_decision_exists = stale
            assert adapter.process_call(_cut(eid))["error"] == "duplicate_sid"
        ledger.episode_decision_exists = real
        assert adapter.harness.ledger_breaker.total_failures == 0
        assert adapter.process_call(_cut("R-4-after"))["error"] is None
        assert len(_notes()) == 6
    finally:
        adapter.shutdown()


# -- step 2: the database backstop --------------------------------------------

def _raw_insert_original(cur, eid, current_hash):
    cur.execute(
        "INSERT INTO ledger_entries (action_type, node, previous_hash, current_hash, "
        "record_kind, input_data) VALUES (%s, %s, "
        "(SELECT current_hash FROM ledger_entries ORDER BY id DESC LIMIT 1), %s, %s, %s)",
        ("governance_decision", "mortgage", current_hash,
         "governance_decision", json.dumps({"episode_id": eid})))


def test_the_database_refuses_a_second_original_written_around_the_ledger(test_ledger):
    adapter = _adapter()
    try:
        assert adapter.process_call(_cut("R-5"))["error"] is None
        conn = psycopg2.connect(connect_timeout=2, **RAW_PG_CONFIG)
        try:
            with conn.cursor() as cur:
                with pytest.raises(psycopg2.errors.UniqueViolation):
                    _raw_insert_original(cur, "R-5", "f" * 64)
        finally:
            conn.rollback()
            conn.close()
    finally:
        adapter.shutdown()


def test_old_duplicates_leave_boot_running_and_are_reported(test_ledger, capsys):
    adapter = _adapter()
    try:
        assert adapter.process_call(_cut("R-6"))["error"] is None
        [original] = _decisions(_chain())
    finally:
        adapter.shutdown()
    conn = psycopg2.connect(connect_timeout=2, **RAW_PG_CONFIG)
    try:
        with conn.cursor() as cur:
            cur.execute("DROP INDEX idx_unique_original_decision;")
            _raw_insert_original(cur, "R-6", "e" * 64)       # a duplicate from before the rule
        conn.commit()
    finally:
        conn.close()
    again = _adapter()                                       # boot must not fail
    try:
        assert "idx_unique_original_decision was not created" in capsys.readouterr().err
        found = again.harness.ledger.find_episode_duplicates()
        assert [r["current_hash"] for r in found["duplicate_originals"]] == [
            original["current_hash"], "e" * 64]
        assert found["replaced_more_than_once"] == []
        # without the index the lock check still refuses a new duplicate
        ledger = again.harness.ledger
        ledger.episode_decision_exists = lambda eid: False
        assert again.process_call(_cut("R-6"))["ledger_write_failed"] is True
        assert len([d for d in _decisions(_chain())
                    if d["input_data"]["episode_id"] == "R-6"]) == 2
    finally:
        again.shutdown()
