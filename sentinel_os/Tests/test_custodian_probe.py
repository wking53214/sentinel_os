"""The customer's probe catches what custodian enrollment can only record.

Enrollment leaves one party able to place a key: the custodian's own
operator. And a stolen customer key keeps working until it is revoked. Both
show up in the custodian's log, but only if the customer's side reads it
against what it knows: its own key, the custodian log key it recorded at
setup, and its own record of the requests it signed.

No database and no network: the custodian runs in a FastAPI TestClient.

Run: pytest Tests/test_custodian_probe.py -q
"""
import hashlib

import pytest
from fastapi.testclient import TestClient

import twin_custody as tc
import twin_detector
from twin_custodian import OPERATOR_SECRET_ENV, CustodianState, build_app
from twin_probe import assess_custodian_log, read_sent_nonces
from Tests.test_custodian_enrollment import enroll_replica

REPLICA = "replica-probe"
URL = "http://custodian.test"


@pytest.fixture
def desk(tmp_path, monkeypatch):
    state = CustodianState(str(tmp_path / "custodian"))
    client = TestClient(build_app(state))
    priv, pub = tc.generate_signing_keypair()
    assert enroll_replica(client, state, REPLICA, priv, pub).status_code == 200
    # the customer's decrypt client talks to this custodian
    monkeypatch.setattr(twin_detector.httpx, "post",
                        lambda url, json, timeout: client.post(url.removeprefix(URL), json=json))
    recipient = client.get("/public-keys").json()["recipient_pub"]
    nonces = tmp_path / "sent_nonces.txt"
    return {"state": state, "client": client, "priv": priv, "pub": pub,
            "recipient": recipient, "nonces": str(nonces),
            "log_key": state.keys["log_sign_pub"]}


def _envelope(desk, primary_id=1):
    aad = {"replica_id": REPLICA, "primary_id": primary_id, "current_hash": "h" * 64}
    return tc.seal(b"row", desk["recipient"], aad), aad


def _log(desk):
    return desk["client"].get("/audit-log", params={"replica_id": REPLICA}).json()


def _assess(desk, **override):
    args = dict(pinned_log_sign_pub=desk["log_key"], customer_sign_pub=desk["pub"],
                sent_nonces=read_sent_nonces(desk["nonces"]))
    args.update(override)
    return assess_custodian_log(_log(desk), **args)


def test_the_customers_own_requests_are_clean(desk):
    decryptor = twin_detector.OptionDDecryptor(URL, REPLICA, desk["priv"], "customer",
                                               sent_nonces_file=desk["nonces"])
    envelope, aad = _envelope(desk)
    assert decryptor.open(envelope, aad) == b"row"
    report = _assess(desk)
    assert report["log_verified"]["ok"] and report["findings"] == []
    assert report["foreign_registrations"] == [] and report["unrequested_grants"] == []


def test_a_stolen_key_used_by_someone_else_is_flagged(desk):
    thief = twin_detector.OptionDDecryptor(URL, REPLICA, desk["priv"], "customer")  # same key
    envelope, aad = _envelope(desk)
    thief.open(envelope, aad)
    report = _assess(desk)
    assert report["unrequested_grants"] and "never requested" in report["findings"][0]
    # without the customer's record the check does not run and finds nothing
    assert _assess(desk, sent_nonces=None)["unrequested_grants"] is None


def test_a_key_placed_by_the_custodian_operator_is_flagged(desk, monkeypatch):
    """The residual risk of enrollment: the custodian's own operator revokes
    the customer's key, lists one of its own, and registers it. Every step is
    authorized, so the custodian grants it; the customer's probe catches it."""
    state, client = desk["state"], desk["client"]
    monkeypatch.setenv(OPERATOR_SECRET_ENV, "custodian-operator-test-secret")
    client.post("/revoke-key", json={"replica_id": REPLICA, "customer_sign_pub": desk["pub"]},
                headers={"Authorization": "Bearer custodian-operator-test-secret"})
    rogue_priv, rogue_pub = tc.generate_signing_keypair()
    assert enroll_replica(client, state, REPLICA, rogue_priv, rogue_pub).status_code == 200
    report = _assess(desk)
    assert report["foreign_registrations"] and "not the customer's" in report["findings"][0]
    assert [r["by"] for r in report["revocations"]] == ["operator"]


def test_a_log_rewritten_and_resigned_passes_only_without_the_pin(desk):
    body = _log(desk)
    forger_priv, forger_pub = tc.generate_signing_keypair()
    prev, events = "genesis", []
    for ev in body["events"]:      # rewrite history: drop the key, re-chain, re-sign
        core = {k: v for k, v in ev.items() if k not in ("curr_hash", "sig", "prev_hash")}
        core.pop("customer_sign_pub", None)
        core["prev_hash"] = prev
        curr = hashlib.sha256(tc.canonical_json(core)).hexdigest()
        events.append({**core, "curr_hash": curr,
                       "sig": tc.sign({**core, "curr_hash": curr}, forger_priv)})
        prev = curr
    forged = {"events": events, "log_sign_pub": forger_pub}
    assert assess_custodian_log(forged)["log_verified"]["ok"] is True       # unpinned: fooled
    pinned = assess_custodian_log(forged, pinned_log_sign_pub=desk["log_key"])
    assert pinned["log_verified"]["ok"] is False


def test_a_missing_nonce_record_reads_as_empty(tmp_path):
    assert read_sent_nonces(None) is None
    assert read_sent_nonces(str(tmp_path / "absent.txt")) == set()
    path = tmp_path / "n.txt"
    path.write_text("a\n\nb\n")
    assert read_sent_nonces(str(path)) == {"a", "b"}


def test_signing_pub_of_matches_the_generated_key():
    priv, pub = tc.generate_signing_keypair()
    assert tc.signing_pub_of(priv) == pub
