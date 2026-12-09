"""Step 81: a changed resubmission under a recorded episode id that says
"correction": true is recorded as a new decision replacing the newest one
under that id (replaces_hash). Without it, it is still a conflict.

Run: pytest Tests/test_episode_correction.py -q
"""
from sentinel_worker import CORRECTION_KEY, EPISODE_CONFLICT
from Tests.test_binding_precedent_first_light import _chain, _decisions
from Tests.test_episode_conflict import _adapter, _cut


def _corrected(eid, granted):
    return dict(_cut(eid, granted=granted), **{CORRECTION_KEY: True})


def test_a_declared_correction_replaces_the_newest_decision(test_ledger):
    adapter = _adapter()
    try:
        assert adapter.process_call(_cut("K-1"))["error"] is None
        assert adapter.process_call(_corrected("K-1", 200000.0))["error"] is None
        assert adapter.process_call(_corrected("K-1", 150000.0))["error"] is None
        first, second, third = _decisions(_chain())
        assert first["replaces_hash"] is None
        assert second["replaces_hash"] == first["current_hash"]
        assert third["replaces_hash"] == second["current_hash"]
        # a redelivery of a correction already recorded is a duplicate
        assert adapter.process_call(_corrected("K-1", 150000.0))["error"] == "duplicate_sid"
        assert len(_decisions(_chain())) == 3
        assert adapter.harness.ledger.verify_chain()["ok"] is True
    finally:
        adapter.shutdown()


def test_without_the_declaration_a_change_is_still_a_conflict(test_ledger):
    adapter = _adapter()
    try:
        adapter.process_call(_cut("K-2"))
        for flag in (None, False, "true", 1):
            payload = _cut("K-2", granted=200000.0)
            if flag is not None:
                payload[CORRECTION_KEY] = flag
            assert adapter.process_call(payload)["error"] == EPISODE_CONFLICT, flag
        assert len(_decisions(_chain())) == 1
    finally:
        adapter.shutdown()


def test_a_correction_for_an_episode_never_recorded_is_an_ordinary_decision(test_ledger):
    adapter = _adapter()
    try:
        assert adapter.process_call(_corrected("K-3", 200000.0))["error"] is None
        [row] = _decisions(_chain())
        assert row["replaces_hash"] is None
    finally:
        adapter.shutdown()


def test_step_92_a_correction_back_to_earlier_content_is_recorded(test_ledger):
    """Retest 10, defect 5: A, then B, then a correction back to A's content
    was acked as a duplicate, leaving B in force."""
    adapter = _adapter()
    try:
        adapter.process_call(_cut("K-4"))
        assert adapter.process_call(_corrected("K-4", 200000.0))["error"] is None
        back = dict(_cut("K-4"), **{CORRECTION_KEY: True})
        assert adapter.process_call(back)["error"] is None
        first, second, third = _decisions(_chain())
        assert third["replaces_hash"] == second["current_hash"]
        assert adapter.process_call(back)["error"] == "duplicate_sid"     # now the newest
    finally:
        adapter.shutdown()


def test_step_92_a_correction_of_a_decision_with_no_digest_is_recorded(test_ledger, monkeypatch):
    import governance_harness
    adapter = _adapter()
    try:
        monkeypatch.setattr(governance_harness, "EPISODE_DIGEST_KEY", "not_the_digest")
        adapter.process_call(_cut("K-5"))                    # as written before step 68
        monkeypatch.undo()
        assert adapter.harness.ledger.episode_decision_digests("K-5") == [None]
        assert adapter.process_call(_cut("K-5", granted=200000.0))["error"] == "duplicate_sid"
        assert adapter.process_call(_corrected("K-5", 200000.0))["error"] is None
        first, second = _decisions(_chain())
        assert second["replaces_hash"] == first["current_hash"]
    finally:
        adapter.shutdown()
