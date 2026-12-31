"""The custodian opens only the row the customer signed for.

Every replica on custody model D is sealed to the custodian's one key. The
signature on a decrypt request covers the replica and the row id, and the
envelope was opened in a slot the request named beside them, unchecked: a
customer that held a copy of another's envelope could sign for a row of its
own, send the other's envelope, and read it, while the log showed a grant for
its own row. No database: the custodian is file-backed.
"""

import base64

import pytest
from fastapi.testclient import TestClient

import twin_custody as tc
from Tests.test_custodian_enrollment import enroll_replica
from twin_custodian import CustodianState, build_app, verify_audit_log
from twin_detector import OptionDDecryptor

A, B = "replica-a", "replica-b"


@pytest.fixture
def desk(tmp_path):
    state = CustodianState(str(tmp_path / "custodian"))
    client = TestClient(build_app(state), raise_server_exceptions=False)
    keys = {r: tc.generate_signing_keypair() for r in (A, B)}
    for replica, (priv, pub) in keys.items():
        assert enroll_replica(client, state, replica, priv, pub,
                              listing={r: k[1] for r, k in keys.items()}).status_code == 200
    return state, client, {r: k[0] for r, k in keys.items()}


def _sealed(state, replica, primary_id, text):
    aad = {"replica_id": replica, "primary_id": primary_id, "current_hash": f"{primary_id}" * 64}
    return tc.seal(text, state.keys["recipient_pub"], aad), aad


def _ask(client, priv, envelope, aad, replica=A, primary_id=1, nonce="n-1", over=None):
    auth = {"replica_id": replica, "primary_id": primary_id, "nonce": nonce, "requester": "audit"}
    return client.post("/decrypt", json={**auth, "envelope": envelope, "aad": aad,
                                         "auth_sig": tc.sign(auth, priv), **(over or {})})


def _decrypts(client, replica):
    served = client.get("/audit-log", params={"replica_id": replica}).json()
    assert verify_audit_log(served["events"], served["log_sign_pub"])["ok"]
    return [e for e in served["events"] if e["event"] == "decrypt"]


def test_another_customers_row_does_not_open(desk):
    state, client, priv = desk
    envelope, aad = _sealed(state, B, 7, b"B's row")
    # signed for A's own row 1; for A's row 7; and claiming the slot is A's
    for n, (pid, slot) in enumerate([(1, aad), (7, aad), (7, {**aad, "replica_id": A})]):
        made = _ask(client, priv[A], envelope, slot, primary_id=pid, nonce=f"n-{n}")
        assert made.status_code == 422 and "plaintext_b64" not in made.json()
    assert [e["granted"] for e in _decrypts(client, A)] == [False] * 3
    # and signing for B needs B's key
    assert _ask(client, priv[A], envelope, aad, replica=B, primary_id=7,
                nonce="n-9").status_code == 403


def test_another_row_of_ones_own_needs_its_own_signature(desk):
    state, client, priv = desk
    envelope, aad = _sealed(state, A, 2, b"row two")
    assert _ask(client, priv[A], envelope, aad, primary_id=1).status_code == 422
    assert _ask(client, priv[A], envelope, aad, primary_id=2, nonce="n-2").status_code == 200


def test_the_customers_own_decryptor_still_reads_its_rows(desk, monkeypatch):
    state, client, priv = desk
    envelope, aad = _sealed(state, A, 1, b"row one")
    monkeypatch.setattr("twin_detector.httpx.post",
                        lambda url, json, timeout: client.post("/decrypt", json=json))
    assert OptionDDecryptor("http://custodian", A, priv[A], "audit").open(envelope, aad) == b"row one"
    made = _ask(client, priv[A], envelope, aad)
    assert base64.b64decode(made.json()["plaintext_b64"]) == b"row one"
    assert [(e["primary_id"], e["granted"]) for e in _decrypts(client, A)] == [(1, True)] * 2


@pytest.mark.parametrize("over, status", [
    ({"auth_sig": 5}, 403), ({"auth_sig": None}, 403), ({"auth_sig": "not base64"}, 403),
    ({"envelope": None}, 422), ({"envelope": [1]}, 422), ({"aad": "x"}, 422),
    ({"envelope": {"v": 1, "alg": tc.ENVELOPE_ALG, "epk": 5}}, 422)])
def test_a_malformed_request_is_a_logged_refusal(desk, over, status):
    state, client, priv = desk
    envelope, aad = _sealed(state, A, 1, b"row one")
    assert _ask(client, priv[A], envelope, aad, over=over).status_code == status
    assert [e["granted"] for e in _decrypts(client, A)] == [False]
