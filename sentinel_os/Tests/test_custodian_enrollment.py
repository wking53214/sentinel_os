"""Custodian enrollment: who may register, change and revoke a customer key.

A key is registered only when the custodian's own operator listed it for the
replica (the enrollment file) and the registration is signed with it. A key
change needs the current key's signature as well, unless the current key was
revoked. A key is revoked by its own signature or by the custodian operator's
secret, stops working at once, and can never be registered again.

No database and no network: the custodian runs in a FastAPI TestClient.

Run: pytest Tests/test_custodian_enrollment.py -q
"""
import json
import os

import pytest
from fastapi.testclient import TestClient

import twin_custody as tc
from twin_custodian import (OPERATOR_SECRET_ENV, CustodianState, build_app,
                            registration_payload, revocation_payload, rotation_payload)

REPLICA = "replica-enroll"


def write_enrollment(state, listing, mode=0o600):
    """The custodian operator's list, written the way the operator keeps it."""
    path = state.enrollment_path
    if os.path.exists(path):
        os.unlink(path)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w") as fh:
        json.dump(listing, fh)
    os.chmod(path, mode)


def enroll_replica(client, state, replica_id, priv, pub, listing=None, prev_sig=None):
    """List pub for replica_id (adding to any listing given) and register it,
    signed with priv. Returns the response."""
    write_enrollment(state, dict(listing or {}, **{replica_id: pub}))
    body = {"replica_id": replica_id, "customer_sign_pub": pub,
            "reg_sig": tc.sign(registration_payload(replica_id, pub), priv)}
    if prev_sig is not None:
        body["prev_sig"] = prev_sig
    return client.post("/register-replica", json=body)


@pytest.fixture
def custodian(tmp_path):
    state = CustodianState(str(tmp_path / "custodian"))
    return state, TestClient(build_app(state))


def _keys():
    return tc.generate_signing_keypair()


def _register(client, pub, priv, replica=REPLICA, **extra):
    body = {"replica_id": replica, "customer_sign_pub": pub,
            "reg_sig": tc.sign(registration_payload(replica, pub), priv), **extra}
    return client.post("/register-replica", json=body)


def _decrypt_status(client, priv, replica=REPLICA, nonce="n-1"):
    """Authorization is checked before the envelope is opened, so a junk
    envelope shows whether the key is still accepted: 422 past the key check,
    403 at it."""
    auth = {"replica_id": replica, "primary_id": 1, "nonce": nonce, "requester": "customer"}
    body = {"replica_id": replica, "primary_id": 1, "envelope": {}, "aad": {},
            "requester": "customer", "nonce": nonce, "auth_sig": tc.sign(auth, priv)}
    return client.post("/decrypt", json=body)


def _log(client):
    return client.get("/audit-log", params={"replica_id": REPLICA}).json()["events"]


# -- registration ------------------------------------------------------------

def test_no_enrollment_list_means_no_registration(custodian):
    state, client = custodian
    priv, pub = _keys()
    made = _register(client, pub, priv)
    assert made.status_code == 503 and "enrollment list" in made.json()["detail"]
    [entry] = _log(client)
    assert entry["granted"] is False and entry["customer_sign_pub"] == pub


def test_a_list_others_can_read_or_a_link_is_refused(custodian, tmp_path):
    state, client = custodian
    priv, pub = _keys()
    write_enrollment(state, {REPLICA: pub}, mode=0o644)
    assert _register(client, pub, priv).status_code == 503
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({REPLICA: pub}))
    os.chmod(target, 0o600)
    os.unlink(state.enrollment_path)
    os.symlink(target, state.enrollment_path)
    assert _register(client, pub, priv).status_code == 503


def test_a_key_the_operator_did_not_list_is_refused_and_logged_in_full(custodian):
    state, client = custodian
    priv, pub = _keys()
    thief_priv, thief_pub = _keys()
    write_enrollment(state, {REPLICA: pub})
    made = _register(client, thief_pub, thief_priv)
    assert made.status_code == 403 and "listed" in made.json()["detail"]
    [entry] = _log(client)
    assert entry["customer_sign_pub"] == thief_pub and entry["granted"] is False
    assert _register(client, pub, priv, replica="replica-other").status_code == 403


def test_registration_must_be_signed_by_the_key_registered(custodian):
    state, client = custodian
    priv, pub = _keys()
    other_priv, _ = _keys()
    write_enrollment(state, {REPLICA: pub})
    assert _register(client, pub, other_priv).status_code == 403
    no_sig = client.post("/register-replica", json={"replica_id": REPLICA,
                                                     "customer_sign_pub": pub})
    assert no_sig.status_code == 403
    assert state.replicas == {}


def test_a_listed_and_signed_key_registers_and_a_repeat_is_harmless(custodian):
    state, client = custodian
    priv, pub = _keys()
    made = enroll_replica(client, state, REPLICA, priv, pub)
    assert made.status_code == 200 and made.json()["key_fp"] == tc.fingerprint(pub)
    assert _register(client, pub, priv).status_code == 200
    assert state.replicas == {REPLICA: pub}
    granted = [e for e in _log(client) if e["granted"]]
    assert len(granted) == 2 and all(e["customer_sign_pub"] == pub for e in granted)
    assert _decrypt_status(client, priv).status_code == 422      # key accepted


# -- key change: two proofs --------------------------------------------------

def test_a_key_change_needs_the_current_key_and_the_listing(custodian):
    state, client = custodian
    old_priv, old_pub = _keys()
    new_priv, new_pub = _keys()
    enroll_replica(client, state, REPLICA, old_priv, old_pub)
    # the listing alone does not move the replica
    write_enrollment(state, {REPLICA: new_pub})
    refused = _register(client, new_pub, new_priv)
    assert refused.status_code == 403 and "current key" in refused.json()["detail"]
    assert state.replicas[REPLICA] == old_pub
    # listing plus the current key's signature does
    prev_sig = tc.sign(rotation_payload(REPLICA, old_pub, new_pub), old_priv)
    assert _register(client, new_pub, new_priv, prev_sig=prev_sig).status_code == 200
    assert state.replicas[REPLICA] == new_pub
    last = _log(client)[-1]
    assert last["previous_customer_sign_pub"] == old_pub
    # the old key is retired: it no longer works and can never come back
    assert _decrypt_status(client, old_priv).status_code == 403
    assert _decrypt_status(client, new_priv, nonce="n-2").status_code == 422
    write_enrollment(state, {REPLICA: old_pub})
    back = _register(client, old_pub, old_priv,
                     prev_sig=tc.sign(rotation_payload(REPLICA, new_pub, old_pub), new_priv))
    assert back.status_code == 403 and "retired" in back.json()["detail"]


def test_a_stolen_key_alone_cannot_move_the_replica_to_the_thief(custodian):
    state, client = custodian
    priv, pub = _keys()
    thief_priv, thief_pub = _keys()
    enroll_replica(client, state, REPLICA, priv, pub)
    prev_sig = tc.sign(rotation_payload(REPLICA, pub, thief_pub), priv)   # with the stolen key
    assert _register(client, thief_pub, thief_priv, prev_sig=prev_sig).status_code == 403
    assert state.replicas[REPLICA] == pub


# -- revocation --------------------------------------------------------------

def test_a_key_revokes_itself_at_once_and_a_repeat_is_harmless(custodian):
    state, client = custodian
    priv, pub = _keys()
    enroll_replica(client, state, REPLICA, priv, pub)
    body = {"replica_id": REPLICA, "customer_sign_pub": pub,
            "revoke_sig": tc.sign(revocation_payload(REPLICA, pub), priv)}
    made = client.post("/revoke-key", json=body)
    assert made.status_code == 200 and made.json()["already_retired"] is False
    refused = _decrypt_status(client, priv)
    assert refused.status_code == 403 and refused.json()["detail"] == "customer key revoked"
    again = client.post("/revoke-key", json=body)
    assert again.status_code == 200 and again.json()["already_retired"] is True
    # and it can never be registered again
    assert enroll_replica(client, state, REPLICA, priv, pub).status_code == 403


def test_a_revocation_cannot_touch_a_key_it_was_not_signed_by(custodian):
    state, client = custodian
    priv, pub = _keys()
    other_priv, other_pub = _keys()
    enroll_replica(client, state, REPLICA, priv, pub)
    forged = {"replica_id": REPLICA, "customer_sign_pub": pub,
              "revoke_sig": tc.sign(revocation_payload(REPLICA, pub), other_priv)}
    assert client.post("/revoke-key", json=forged).status_code == 403
    not_this_replica = {"replica_id": REPLICA, "customer_sign_pub": other_pub,
                        "revoke_sig": tc.sign(revocation_payload(REPLICA, other_pub), other_priv)}
    assert client.post("/revoke-key", json=not_this_replica).status_code == 403
    assert _decrypt_status(client, priv).status_code == 422
    assert all(e["granted"] is False for e in _log(client) if e["event"] == "revoke_key")


def test_the_operator_revokes_with_its_secret_only(custodian, monkeypatch):
    state, client = custodian
    priv, pub = _keys()
    enroll_replica(client, state, REPLICA, priv, pub)
    body = {"replica_id": REPLICA, "customer_sign_pub": pub}
    monkeypatch.delenv(OPERATOR_SECRET_ENV, raising=False)
    assert client.post("/revoke-key", json=body).status_code == 503
    monkeypatch.setenv(OPERATOR_SECRET_ENV, "custodian-operator-test-secret")
    assert client.post("/revoke-key", json=body,
                       headers={"Authorization": "Bearer wrong"}).status_code == 401
    made = client.post("/revoke-key", json=body,
                       headers={"Authorization": "Bearer custodian-operator-test-secret"})
    assert made.status_code == 200
    assert _decrypt_status(client, priv).status_code == 403
    revokes = [e for e in _log(client) if e["event"] == "revoke_key"]
    assert [(e["by"], e["granted"]) for e in revokes] == [
        ("operator", False), ("operator", False), ("operator", True)]


def test_after_a_lost_key_is_revoked_the_listing_and_new_key_suffice(custodian, monkeypatch):
    state, client = custodian
    lost_priv, lost_pub = _keys()
    new_priv, new_pub = _keys()
    enroll_replica(client, state, REPLICA, lost_priv, lost_pub)
    monkeypatch.setenv(OPERATOR_SECRET_ENV, "custodian-operator-test-secret")
    client.post("/revoke-key", json={"replica_id": REPLICA, "customer_sign_pub": lost_pub},
                headers={"Authorization": "Bearer custodian-operator-test-secret"})
    assert enroll_replica(client, state, REPLICA, new_priv, new_pub).status_code == 200
    assert _decrypt_status(client, new_priv).status_code == 422


def test_retired_keys_survive_a_restart(custodian):
    state, client = custodian
    priv, pub = _keys()
    enroll_replica(client, state, REPLICA, priv, pub)
    client.post("/revoke-key", json={"replica_id": REPLICA, "customer_sign_pub": pub,
                                     "revoke_sig": tc.sign(revocation_payload(REPLICA, pub), priv)})
    again = CustodianState(state.home)
    assert again.usable_key(REPLICA) == (None, "customer key revoked")
