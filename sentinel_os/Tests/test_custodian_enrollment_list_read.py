"""The custodian's enrollment list: what happens when something odd sits at its path.

A pipe or a directory left where the operator's list belongs must be refused
the way any other unusable list is: a 503 that is logged, at once, with the
custodian's lock released. Before this change a pipe held the lock until
something wrote to it (so decrypt and statement requests queued behind it),
and a directory raised an unhandled error that left no log entry.

No database and no network: the custodian runs in a FastAPI TestClient.

Run: pytest Tests/test_custodian_enrollment_list_read.py -q
"""
import os
import threading

import pytest
from fastapi.testclient import TestClient

import twin_custody as tc
from twin_custodian import CustodianState, build_app, registration_payload

REPLICA = "replica-list-read"
WAIT = 5.0


@pytest.fixture
def custodian(tmp_path):
    state = CustodianState(str(tmp_path / "custodian"))
    return state, TestClient(build_app(state), raise_server_exceptions=False)


def _attempt(client):
    """Post one registration from a thread so a hang fails the test instead of
    freezing the run. Returns (finished, status code or None)."""
    priv, pub = tc.generate_signing_keypair()
    body = {"replica_id": REPLICA, "customer_sign_pub": pub,
            "reg_sig": tc.sign(registration_payload(REPLICA, pub), priv)}
    out = {}

    def run():
        out["status"] = client.post("/register-replica", json=body).status_code

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(WAIT)
    return not worker.is_alive(), out.get("status")


def _refused_entries(client):
    events = client.get("/audit-log", params={"replica_id": REPLICA}).json()["events"]
    return [e for e in events if e["event"] == "register_replica" and e["granted"] is False]


def test_a_pipe_in_place_of_the_list_is_refused_at_once(custodian):
    state, client = custodian
    os.mkfifo(state.enrollment_path, 0o600)
    finished, status = _attempt(client)
    assert finished, "the custodian blocked on a pipe at the list path"
    assert status == 503
    assert len(_refused_entries(client)) == 1


def test_a_pipe_does_not_hold_the_lock_other_requests_need(custodian):
    state, client = custodian
    os.mkfifo(state.enrollment_path, 0o600)
    _attempt(client)
    done = []
    probe = threading.Thread(target=lambda: done.append(state.usable_key(REPLICA)), daemon=True)
    probe.start()
    probe.join(WAIT)
    assert done == [(None, "replica not registered with custodian")]


def test_a_directory_in_place_of_the_list_is_refused_and_logged(custodian):
    state, client = custodian
    os.mkdir(state.enrollment_path, 0o700)
    finished, status = _attempt(client)
    assert finished and status == 503
    assert len(_refused_entries(client)) == 1


def test_a_refused_list_does_not_leak_a_file_descriptor(custodian):
    state, client = custodian
    os.mkdir(state.enrollment_path, 0o700)
    before = len(os.listdir("/proc/self/fd"))
    for _ in range(40):
        _attempt(client)
    assert len(os.listdir("/proc/self/fd")) - before < 10
