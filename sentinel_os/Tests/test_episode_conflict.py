"""Step 69: a resubmission under a recorded episode id with other content is
refused as a conflict and dead-lettered, not acked as a duplicate; a
redelivery of the same content is still acked as already done.

Run: pytest Tests/test_episode_conflict.py -q
"""
from types import SimpleNamespace

from cassettes.mortgage_cassette import MortgageCassette
from governance_harness import GovernanceHarness
from queue_schema import Outcome, Reason
from sentinel_worker import EPISODE_CONFLICT, GovernanceHarnessJobAdapter, SentinelWorker
from Tests.test_worker_precedent_watch_only import PG_CONFIG


class Approves:
    def safety_check(self, action, details):
        return {"safe": True, "reasoning": "stub", "model_identity": "stub", "cost": None}


def _adapter():
    harness = GovernanceHarness(PG_CONFIG, MortgageCassette())
    harness.decider = Approves()
    return GovernanceHarnessJobAdapter(harness)


def _cut(eid, granted=250000.0, reason="appraised value came in below contract price"):
    return {"episode_id": eid, "requested": {"amount": 300000.0},
            "actual": {"amount": granted}, "outcome_reasons": [reason]}


def _rows(adapter, eid):
    return [d for d in adapter.harness.ledger.get_decisions(limit=50)
            if d["input_data"].get("episode_id") == eid]


def test_a_redelivery_of_the_same_content_is_still_a_duplicate(test_ledger):
    adapter = _adapter()
    try:
        assert adapter.process_call(_cut("X-1"))["error"] is None
        again = adapter.process_call(_cut("X-1"))
        assert again["error"] == "duplicate_sid"
        assert len(_rows(adapter, "X-1")) == 1
    finally:
        adapter.shutdown()


def test_a_changed_resubmission_under_the_same_id_is_a_conflict(test_ledger):
    adapter = _adapter()
    try:
        adapter.process_call(_cut("X-2"))
        for changed in (_cut("X-2", granted=200000.0),
                        _cut("X-2", reason="updated debt-to-income calculation required a reduced loan amount")):
            result = adapter.process_call(changed)
            assert result["error"] == EPISODE_CONFLICT and result["sid"] == "X-2"
            assert "new episode id" in result["detail"]
        [row] = _rows(adapter, "X-2")                         # nothing more was written
        assert row["output"]["approved"] is True
    finally:
        adapter.shutdown()


def test_a_row_without_a_digest_still_reads_as_a_duplicate(test_ledger, monkeypatch):
    """A decision written before step 68 sealed no digest and cannot be compared."""
    adapter = _adapter()
    try:
        adapter.process_call(_cut("X-3"))
        monkeypatch.setattr(adapter.harness.ledger, "episode_decision_digests", lambda eid: [None])
        assert adapter.process_call(_cut("X-3", granted=1.0))["error"] == "duplicate_sid"
    finally:
        adapter.shutdown()


def test_a_failed_digest_read_is_retried_not_acked(test_ledger, monkeypatch):
    adapter = _adapter()
    try:
        adapter.process_call(_cut("X-4"))

        def down(eid):
            raise RuntimeError("pool dead")
        monkeypatch.setattr(adapter.harness.ledger, "episode_decision_digests", down)
        assert adapter.process_call(_cut("X-4"))["ledger_write_failed"] is True
    finally:
        adapter.shutdown()


class _Queue:
    def __init__(self):
        self.acked, self.failed = [], []

    def ack(self, job):
        self.acked.append(job.id)
        return Outcome.OK

    def fail(self, job, reason, detail, retryable=True):
        self.failed.append((job.id, reason, detail, retryable))
        return Outcome.DEAD, 0


def test_the_worker_dead_letters_a_conflict_with_its_error(test_ledger):
    adapter = _adapter()
    try:
        adapter.process_call(_cut("X-5"))
        queue = _Queue()
        worker = SentinelWorker(adapter, queue, worker_id="conflict-test")
        job = SimpleNamespace(id="X-5", attempt=1, payload=_cut("X-5", granted=200000.0))
        assert worker.handle_one(job) is Outcome.DEAD
        assert queue.acked == []
        [(job_id, reason, detail, retryable)] = queue.failed
        assert job_id == "X-5" and reason is Reason.DATA_CORRUPTION and retryable is False
        assert EPISODE_CONFLICT in detail
    finally:
        adapter.shutdown()
