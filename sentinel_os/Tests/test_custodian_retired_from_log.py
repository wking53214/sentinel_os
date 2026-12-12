"""A revoked or replaced key stays retired even if the retired list is lost.

The custodian keeps its retired keys in a file, and every revocation and key
change is also a custodian-signed record in its audit log. At startup it
retires again any key the log says was retired but the file lacks, so
deleting or rolling back the file does not bring a revoked key back. A line
in the log without the custodian's signature retires nothing.

No database and no network: the custodian runs in a FastAPI TestClient.

Run: pytest Tests/test_custodian_retired_from_log.py -q
"""
import json
import os

import pytest
from fastapi.testclient import TestClient

import twin_custody as tc
from twin_custodian import (OPERATOR_SECRET_ENV, CustodianState, build_app,
                            registration_payload, revocation_payload, rotation_payload)

REPLICA = "replica-from-log"


def _write_list(state, listing):
    if os.path.lexists(state.enrollment_path):
        os.unlink(state.enrollment_path)
    fd = os.open(state.enrollment_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(listing, fh)


def _enroll(client, state, priv, pub, prev_sig=None):
    _write_list(state, {REPLICA: pub})
    body = {"replica_id": REPLICA, "customer_sign_pub": pub,
            "reg_sig": tc.sign(registration_payload(REPLICA, pub), priv)}
    if prev_sig is not None:
        body["prev_sig"] = prev_sig
    return client.post("/register-replica", json=body)


def _revoke(client, priv, pub):
    return client.post("/revoke-key", json={
        "replica_id": REPLICA, "customer_sign_pub": pub,
        "revoke_sig": tc.sign(revocation_payload(REPLICA, pub), priv)})


@pytest.fixture
def custodian(tmp_path):
    state = CustodianState(str(tmp_path / "custodian"))
    return state, TestClient(build_app(state), raise_server_exceptions=False)


def _restart(state):
    return CustodianState(state.home)


def test_a_revoked_key_stays_revoked_when_the_retired_list_is_deleted(custodian):
    state, client = custodian
    priv, pub = tc.generate_signing_keypair()
    assert _enroll(client, state, priv, pub).status_code == 200
    assert _revoke(client, priv, pub).status_code == 200
    os.unlink(state.retired_path)
    again = _restart(state)
    assert again.usable_key(REPLICA) == (None, "customer key revoked")
    # the list is whole again on disk, so the next restart needs no repair
    assert pub in json.load(open(again.retired_path))
    assert pub in again.retired and again.retired[pub]["restored_from"] == "audit_log"


def test_a_revoked_key_stays_revoked_when_the_retired_list_is_an_old_copy(custodian):
    state, client = custodian
    priv, pub = tc.generate_signing_keypair()
    _enroll(client, state, priv, pub)
    old_copy = dict(state.retired)  # taken before the revocation: empty
    _revoke(client, priv, pub)
    with open(state.retired_path, "w") as fh:
        json.dump(old_copy, fh)
    assert _restart(state).usable_key(REPLICA) == (None, "customer key revoked")


def test_a_replaced_key_stays_replaced_when_the_retired_list_is_deleted(custodian):
    state, client = custodian
    old_priv, old_pub = tc.generate_signing_keypair()
    new_priv, new_pub = tc.generate_signing_keypair()
    _enroll(client, state, old_priv, old_pub)
    prev = tc.sign(rotation_payload(REPLICA, old_pub, new_pub), old_priv)
    assert _enroll(client, state, new_priv, new_pub, prev_sig=prev).status_code == 200
    os.unlink(state.retired_path)
    again = _restart(state)
    assert old_pub in again.retired
    assert again.usable_key(REPLICA) == (new_pub, None)
    # and the old key cannot be listed and registered back in
    again_client = TestClient(build_app(again), raise_server_exceptions=False)
    assert _enroll(again_client, again, old_priv, old_pub).status_code == 403


def test_an_operator_revocation_is_restored_too(custodian, monkeypatch):
    state, client = custodian
    priv, pub = tc.generate_signing_keypair()
    _enroll(client, state, priv, pub)
    monkeypatch.setenv(OPERATOR_SECRET_ENV, "custodian-operator-test-secret")
    done = client.post("/revoke-key", json={"replica_id": REPLICA, "customer_sign_pub": pub},
                       headers={"Authorization": "Bearer custodian-operator-test-secret"})
    assert done.status_code == 200
    os.unlink(state.retired_path)
    again = _restart(state)
    assert again.usable_key(REPLICA) == (None, "customer key revoked")
    assert again.retired[pub]["by"] == "operator"


def test_a_line_without_the_custodians_signature_retires_nothing(custodian):
    state, client = custodian
    priv, pub = tc.generate_signing_keypair()
    _enroll(client, state, priv, pub)
    forged = {"seq": 99, "ts": 1.0, "prev_hash": "x", "event": "revoke_key",
              "replica_id": REPLICA, "customer_sign_pub": pub, "by": "customer",
              "granted": True, "chain": REPLICA, "curr_hash": "x", "sig": "not-a-signature"}
    with open(state.log_path, "a") as fh:
        fh.write(json.dumps(forged) + "\n")
    again = _restart(state)
    assert again.usable_key(REPLICA) == (pub, None)
    assert again.retired == {}
    unsigned = dict(forged)
    del unsigned["sig"]
    with open(state.log_path, "a") as fh:
        fh.write(json.dumps(unsigned) + "\n")
    assert _restart(state).usable_key(REPLICA) == (pub, None)


def test_a_refused_revocation_in_the_log_retires_nothing(custodian):
    state, client = custodian
    priv, pub = tc.generate_signing_keypair()
    other_priv, _ = tc.generate_signing_keypair()
    _enroll(client, state, priv, pub)
    assert _revoke(client, other_priv, pub).status_code == 403  # logged, granted false
    if os.path.exists(state.retired_path):
        os.unlink(state.retired_path)
    assert _restart(state).usable_key(REPLICA) == (pub, None)


def test_a_normal_restart_changes_nothing(custodian):
    state, client = custodian
    priv, pub = tc.generate_signing_keypair()
    _enroll(client, state, priv, pub)
    _revoke(client, priv, pub)
    before = open(state.retired_path).read()
    again = _restart(state)
    assert open(state.retired_path).read() == before
    assert all("restored_from" not in v for v in again.retired.values())
