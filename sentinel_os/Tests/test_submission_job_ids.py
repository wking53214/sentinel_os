"""The ledger seals which submission a decision answers for.

A correction runs under a job id of its own, and its row held only the episode_id, so the
customer's submission check could not match one to the other and reported every correction. The
worker now tells the ledger which job it is running, and the ledger seals the id in the hashed
output where the episode_id does not say. Ingress, queue, worker, ledger and the customer's
detector are the real ones. Requires a live Postgres and a redis-server binary.
"""

import pytest

import twin_custody as tc_
from Tests.conftest import PG_CONFIG
from Tests.test_anchor_guard import _KEY, world  # noqa: F401  (fixture)
from Tests.test_api_require_events import URL, _event, tc  # noqa: F401  (tc: fixture)
from Tests.test_signed_decisions import _CONFIG, SERVICE, _rows, _Yes
from Tests.test_twin_detector_job_ids import _detect, _found, _payload
from Tests.test_verdict_receipts import _params, _record
from canonical_fields import SUBMISSION_JOB_ID_KEY
from cassettes.mortgage_cassette import MortgageCassette
from governance.ledger_postgres import recording_job
from governance_harness import GovernanceHarness
from queue_schema import Outcome, TransmissionQueue
from sentinel_worker import GovernanceHarnessJobAdapter, SentinelWorker
from twin_detector import fetch_primary_feed


@pytest.fixture
def adapter(world):  # noqa: F811
    open_ledger, _, _ = world
    harness = GovernanceHarness({**_CONFIG, "postgres_db": open_ledger.dbname},
                                MortgageCassette(), decider=_Yes(), service_identity=SERVICE)
    yield GovernanceHarnessJobAdapter(harness)
    harness.shutdown()


def _feed(world):  # noqa: F811
    return fetch_primary_feed(f"host={PG_CONFIG['host']} port={PG_CONFIG['port']} "
                              f"dbname={world[0].dbname} user=ledger_reader "
                              f"password=ledger_reader_test_pw")


def _decisions(world):  # noqa: F811
    return [r for r in _rows(world[1]) if r["record_kind"] == "governance_decision"]


def _body(episode_id, amount, event="d", **more):
    event = {**_event(episode_id), "event_id": f"{episode_id}:{event}", "fields": {"amount": amount}}
    return {"episode_id": episode_id, "requested": {"amount": 300000.0}, "events": [event],
            "outcome_reasons": ["reduced based on updated appraisal value on file"], **more}


@pytest.mark.parametrize("deep", [False, True])
def test_a_customers_corrections_are_each_accounted_for(
        world, adapter, tc, monkeypatch, deep):  # noqa: F811
    """Submitted at the ingress, run by the worker, checked by the customer: nothing to report.
    A correction that never reached the ledger is reported as dropped, by its own id."""
    # One queue, opened by each side the way it opens its own (api_server_v2, sentinel_worker.main).
    monkeypatch.setattr(tc.app.state, "queue", TransmissionQueue(redis_url=URL, namespace="sq:jobids"))
    queue = TransmissionQueue(name="jobids", redis_url=URL)
    worker = SentinelWorker(adapter, queue, worker_id="w")
    eid = f"JOB-{deep}"
    submitted = []
    for body in (_body(eid, 250000.0), _body(eid, 240000.0, "d2", correction=True),
                 _body(eid, 230000.0, "d3", correction=True)):
        answer = tc.post("/submit-decision", json=body)
        assert answer.status_code == 202
        submitted.append(answer.json()["job_id"])
        assert worker.handle_one(queue.claim("w", wait_timeout_s=2)) is Outcome.OK
    assert len(set(submitted)) == 3

    rows, feed = _rows(world[1]), _feed(world)
    first, *corrections = _decisions(world)
    assert SUBMISSION_JOB_ID_KEY not in first["decision_output"], "its episode_id says it already"
    assert [c["decision_output"][SUBMISSION_JOB_ID_KEY] for c in corrections] == submitted[1:]
    assert [tc_.hashed_job_id(r) for r in (first, *corrections)] == submitted
    assert adapter.harness.ledger.verify_chain()["ok"] and tc_.verify_gate_record(corrections[0])[0]

    report = _detect(rows, feed, submitted, deep)
    assert (report["verdict"], report["missing"]) == ("CLEAN", [])
    dropped = f"{eid}.correction." + "f" * 64
    assert _found(_detect(rows, feed, [*submitted, dropped], deep)) == [(dropped, "absent_everywhere")]


@pytest.mark.parametrize("deep", [False, True])
def test_a_correction_recorded_before_the_original_answers_for_itself(world, adapter, deep):  # noqa: F811
    """It arrives first, so it is recorded as a first decision. The original is then refused as a
    conflict and has no row: it is the one to report."""
    fix = "J9.correction." + "a" * 64
    with recording_job(fix):
        assert adapter.process_call(_payload("J9", 240000.0, correction=True))["error"] is None
    with recording_job("J9"):
        assert adapter.process_call(_payload("J9"))["error"] == "episode_conflict"
    report = _detect(_rows(world[1]), _feed(world), ["J9", fix], deep)
    assert _found(report) == [("J9", "absent_everywhere")]


@pytest.mark.parametrize("deep", [False, True])
def test_an_older_correction_beside_a_new_one_is_still_named_apart(world, adapter, deep):  # noqa: F811
    old, new = ("J1.correction." + c * 64 for c in "ab")
    adapter.process_call(_payload("J1"))
    adapter.process_call(_payload("J1", 240000.0, correction=True))       # as before: no job id
    with recording_job(new):
        adapter.process_call(_payload("J1", 230000.0, correction=True))
    report = _detect(_rows(world[1]), _feed(world), ["J1", old, new], deep)
    assert _found(report) == [(old, "correction_not_identified")]


def test_a_changed_job_id_breaks_the_rows_hash_and_signature(world, adapter):  # noqa: F811
    with recording_job("J2.correction." + "a" * 64):
        adapter.process_call(_payload("J2"))
    [row] = _decisions(world)
    row["decision_output"] = {**row["decision_output"], SUBMISSION_JOB_ID_KEY: "J3"}
    assert tc_.recompute_current_hash(row) != row["current_hash"]
    assert tc_.verify_row_attestation(row, _KEY.encode())[0] == "invalid"


def test_the_job_id_does_not_outlive_its_job(world, adapter):  # noqa: F811
    with pytest.raises(RuntimeError):
        with recording_job("OTHER"):
            raise RuntimeError("the job failed")
    adapter.process_call(_payload("J4"))
    assert SUBMISSION_JOB_ID_KEY not in _decisions(world)[0]["decision_output"]


def test_a_caller_cannot_state_the_job_id_itself(world, adapter):  # noqa: F811
    with pytest.raises(ValueError, match=SUBMISSION_JOB_ID_KEY):
        adapter.harness.ledger.append_decision(
            _record(output={"approved": True, SUBMISSION_JOB_ID_KEY: "J5"}), governance_params=_params())
    assert not _decisions(world)
