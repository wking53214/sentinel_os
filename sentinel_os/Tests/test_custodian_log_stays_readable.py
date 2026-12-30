"""No request can leave a customer's custodian log unreadable.

Refused requests are logged with what they claimed, and anyone who can reach
the custodian can make one. A value JSON parses but cannot be served (NaN, an
unpaired surrogate) went into the append-only log as it came, and from then on
GET /audit-log failed for that customer, restart or not. No database: the
custodian is file-backed.
"""

import json

import pytest
from fastapi.testclient import TestClient

import twin_custodian
from twin_custodian import CustodianState, build_app, verify_audit_log

R = "replica-a"
SURROGATE = r'"\ud800"'


def _open(home):
    state = CustodianState(str(home))
    return state, TestClient(build_app(state), raise_server_exceptions=False)


def _post(client, path, body):
    return client.post(path, content=body.encode(), headers={"content-type": "application/json"})


def _served(client, replica=None):
    got = client.get("/audit-log", params={} if replica is None else {"replica_id": replica})
    assert got.status_code == 200, got.text
    log = got.json()
    assert verify_audit_log(log["events"], log["log_sign_pub"])["ok"]
    return log["events"]


BAD = [
    ("/decrypt", '{"replica_id": "%s", "primary_id": NaN}'),
    ("/decrypt", '{"replica_id": "%s", "primary_id": [Infinity]}'),
    ("/decrypt", '{"replica_id": "%s", "primary_id": ' + SURROGATE + '}'),
    ("/decrypt", '{"replica_id": "%s", "requester": ' + SURROGATE + '}'),
    ("/decrypt", '{"replica_id": "%s", "nonce": ' + SURROGATE + '}'),
    ("/register-replica", '{"replica_id": "%s", "customer_sign_pub": ' + SURROGATE + '}'),
    ("/register-replica", '{"replica_id": "%s", "customer_sign_pub": "k", "requester": '
     + SURROGATE + '}'),
    ("/revoke-key", '{"replica_id": "%s", "customer_sign_pub": ' + SURROGATE + '}'),
    ("/sign-statement", '{"replica_id": "%s", "decision_hash": ' + SURROGATE + '}'),
    ("/sign-statement", '{"replica_id": "%s", "nonce": ' + SURROGATE + '}'),
]


@pytest.mark.parametrize("path, body", BAD)
def test_a_refused_request_leaves_the_log_readable(tmp_path, path, body):
    _, client = _open(tmp_path / "c")
    assert _post(client, path, body % R).status_code in (401, 403, 422, 503)
    [entry] = _served(client, R)
    assert entry["granted"] is False
    json.dumps(entry, allow_nan=False, ensure_ascii=False).encode()    # any reader can hold it
    assert len(_served(client)) == 1
    _, client = _open(tmp_path / "c")                                  # and after a restart
    assert _served(client, R) == [entry]


def test_an_id_that_cannot_be_written_goes_on_the_custodians_own_chain(tmp_path):
    _, client = _open(tmp_path / "c")
    _post(client, "/decrypt", '{"replica_id": ' + SURROGATE + '}')
    _post(client, "/decrypt", '{"replica_id": {"x": NaN}}')
    assert [e["chain"] for e in _served(client)] == ["", ""]
    assert _served(client, "\\ud800") == []


def test_what_can_be_written_is_logged_as_it_came(tmp_path):
    _, client = _open(tmp_path / "c")
    client.post("/decrypt", json={"replica_id": R, "primary_id": 7, "requester": "Zoë 渡辺",
                                  "nonce": "n"})
    [entry] = _served(client, R)
    assert (entry["primary_id"], entry["requester"], entry["nonce"]) == (7, "Zoë 渡辺", "n")


def test_a_log_already_broken_is_served_again_and_still_verifies(tmp_path, monkeypatch):
    with monkeypatch.context() as before:
        before.setattr(twin_custodian, "_loggable", lambda value: value)
        _, client = _open(tmp_path / "c")
        for path, body in (BAD[0], BAD[3]):
            _post(client, path, body % R)
    _, client = _open(tmp_path / "c")
    client.post("/decrypt", json={"replica_id": R, "primary_id": 7})
    events = _served(client, R)
    assert [e["seq"] for e in events] == [1, 2, 3] and events[0]["primary_id"] != 7
