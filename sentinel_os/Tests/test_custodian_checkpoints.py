"""The custodian's audit log can be checked by each customer on its own.

Step 1: the log keeps one hash chain per replica. Before, it was one chain
for everyone, and the probe fetched only its own replica's records, so any
record in between (another customer's, or a malformed request anyone can
send without a credential) broke the customer's check: a false alarm, on
demand.

No database and no network: the custodian runs in a FastAPI TestClient.

Run: pytest Tests/test_custodian_checkpoints.py -q
"""
import hashlib

import pytest
from fastapi.testclient import TestClient

import twin_custody as tc
from twin_custodian import CUSTODIAN_CHAIN, CustodianState, build_app, verify_audit_log
from twin_probe import assess_custodian_log
from Tests.test_custodian_enrollment import enroll_replica

A, B = "replica-a", "replica-b"


@pytest.fixture
def desk(tmp_path):
    state = CustodianState(str(tmp_path / "custodian"))
    client = TestClient(build_app(state))
    keys = {}
    listing = {}
    for replica in (A, B):
        priv, pub = tc.generate_signing_keypair()
        listing[replica] = pub
        assert enroll_replica(client, state, replica, priv, pub,
                              listing=listing).status_code == 200
        keys[replica] = (priv, pub)
    return {"state": state, "client": client, "keys": keys, "home": str(tmp_path / "custodian"),
            "log_key": state.keys["log_sign_pub"]}


def _log(desk, replica=None):
    params = {"replica_id": replica} if replica is not None else {}
    return desk["client"].get("/audit-log", params=params).json()


def _junk(desk):
    """Requests anyone can send, with no credential, that name no replica or
    a replica that does not exist. Each is a logged refusal."""
    client = desk["client"]
    assert client.post("/sign-statement", json=["not", "an", "object"]).status_code == 422
    assert client.post("/decrypt", json={"replica_id": "no-such-replica"}).status_code == 403
    assert client.post("/decrypt", json={"replica_id": 7}).status_code == 403


def test_junk_requests_do_not_break_a_customers_chain(desk):
    _junk(desk)
    for replica in (A, B):
        body = _log(desk, replica)
        assert verify_audit_log(body["events"], desk["log_key"])["ok"] is True
        assert {ev["chain"] for ev in body["events"]} == {replica}
        report = assess_custodian_log(body, pinned_log_sign_pub=desk["log_key"],
                                      customer_sign_pub=desk["keys"][replica][1])
        assert report["log_verified"]["ok"] is True and report["findings"] == []


def test_each_chain_counts_from_genesis_and_the_whole_log_verifies(desk):
    _junk(desk)
    a = _log(desk, A)["events"]
    assert [ev["seq"] for ev in a] == list(range(1, len(a) + 1))
    assert a[0]["prev_hash"] == "genesis"
    whole = _log(desk)
    result = verify_audit_log(whole["events"], desk["log_key"])
    # A, B, the custodian's own chain, and the chain of the id that does not exist
    assert result["ok"] is True and result["chains"] == 4
    own = [ev for ev in whole["events"] if ev["chain"] == CUSTODIAN_CHAIN]
    assert len(own) == 2   # the malformed statement and the non-text replica id


def test_a_restarted_custodian_continues_each_chain(desk):
    before = _log(desk, A)["events"]
    state = CustodianState(desk["home"])
    client = TestClient(build_app(state))
    client.post("/decrypt", json={"replica_id": A})        # refused, logged on A's chain
    after = client.get("/audit-log", params={"replica_id": A}).json()["events"]
    assert len(after) == len(before) + 1
    assert after[-1]["seq"] == before[-1]["seq"] + 1
    assert after[-1]["prev_hash"] == before[-1]["curr_hash"]
    assert verify_audit_log(after, desk["log_key"])["ok"] is True


def test_an_edit_inside_one_chain_is_still_caught(desk):
    events = _log(desk, A)["events"]
    events[0] = {**events[0], "granted": False}
    result = verify_audit_log(events, desk["log_key"])
    assert result["ok"] is False and result["chain"] == A


def test_a_log_written_before_chains_split_still_verifies(desk):
    """Records with no "chain" field verify as the one chain they were."""
    priv = desk["state"].keys["log_sign_priv"]
    prev, events = "genesis", []
    for seq, replica in enumerate((A, B, A), start=1):
        core = {"seq": seq, "ts": 0.0, "prev_hash": prev, "event": "decrypt",
                "replica_id": replica, "granted": False}
        curr = hashlib.sha256(tc.canonical_json(core)).hexdigest()
        events.append({**core, "curr_hash": curr,
                       "sig": tc.sign({**core, "curr_hash": curr}, priv)})
        prev = curr
    assert verify_audit_log(events, desk["log_key"]) == {"ok": True, "records": 3, "chains": 1}
