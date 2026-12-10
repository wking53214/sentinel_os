"""The custodian's audit log can be checked by each customer on its own.

Step 1: the log keeps one hash chain per replica. Before, it was one chain
for everyone, and the probe fetched only its own replica's records, so any
record in between (another customer's, or a malformed request anyone can
send without a credential) broke the customer's check: a false alarm, on
demand.

Step 2: the custodian signs checkpoints of a chain's head. A copy kept by
someone else catches what the log key alone cannot: the custodian holds
that key, so it can shorten or rewrite its own log and sign the result.

No database and no network: the custodian runs in a FastAPI TestClient.

Run: pytest Tests/test_custodian_checkpoints.py -q
"""
import hashlib

import pytest
from fastapi.testclient import TestClient

import twin_custody as tc
from twin_custodian import (CUSTODIAN_CHAIN, CustodianState, build_app, check_checkpoints,
                            checkpoint_payload, verify_audit_log, verify_checkpoint)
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


# ---------------------------------------------------------------- step 2


def _checkpoint(desk, replica=A):
    body = desk["client"].get("/checkpoint", params={"replica_id": replica}).json()
    assert body["log_sign_pub"] == desk["log_key"]
    return body["checkpoint"]


def _copy(cp, source="twin", recorded_at=1000.0):
    return {"source": source, "checkpoint": cp, "recorded_at": recorded_at}


def _check(desk, copies, replica=A, events=None, **kw):
    events = _log(desk, replica)["events"] if events is None else events
    return check_checkpoints(replica, events, copies, desk["log_key"], **kw)


def _resign(desk, core):
    """Sign a checkpoint body with the custodian's own log key, as a
    dishonest custodian could."""
    payload = checkpoint_payload(core["chain"], core["seq"], core["head_hash"], core["issued_at"])
    return {**payload, "sig": tc.sign(payload, desk["state"].keys["log_sign_priv"])}


def test_a_checkpoint_names_the_head_and_writes_nothing(desk):
    events = _log(desk, A)["events"]
    cp = _checkpoint(desk)
    assert cp["chain"] == A and cp["seq"] == events[-1]["seq"]
    assert cp["head_hash"] == events[-1]["curr_hash"]
    assert verify_checkpoint(cp, desk["log_key"]) is True
    assert _log(desk, A)["events"] == events
    assert desk["client"].get("/checkpoint", params={"replica_id": ""}).status_code == 422


def test_an_honest_log_that_grew_keeps_every_checkpoint(desk):
    first = _checkpoint(desk)
    desk["client"].post("/decrypt", json={"replica_id": A})
    second = _checkpoint(desk)
    result = _check(desk, [_copy(first), _copy(second, "ledger")])
    assert result["findings"] == [] and result["copies"] == 2


def test_a_shortened_log_is_caught(desk):
    """N1: dropping the newest records leaves a log that verifies on its own."""
    desk["client"].post("/decrypt", json={"replica_id": A})
    cp = _checkpoint(desk)
    events = _log(desk, A)["events"][:-1]
    assert verify_audit_log(events, desk["log_key"])["ok"] is True      # fooled alone
    result = _check(desk, [_copy(cp)], events=events)
    assert result["findings"] == [f"custodian log is shorter than the checkpoint at seq "
                                  f"{cp['seq']} kept by twin"]


def test_a_rewritten_log_is_caught(desk):
    cp = _checkpoint(desk)
    events = _log(desk, A)["events"]
    priv = desk["state"].keys["log_sign_priv"]
    prev, forged = "genesis", []
    for ev in events:               # rewrite: drop the key, re-chain, re-sign with the real key
        core = {k: v for k, v in ev.items() if k not in ("curr_hash", "sig", "prev_hash")}
        core.pop("customer_sign_pub", None)
        core["prev_hash"] = prev
        curr = hashlib.sha256(tc.canonical_json(core)).hexdigest()
        forged.append({**core, "curr_hash": curr,
                       "sig": tc.sign({**core, "curr_hash": curr}, priv)})
        prev = curr
    assert verify_audit_log(forged, desk["log_key"])["ok"] is True      # fooled alone
    result = _check(desk, [_copy(cp)], events=forged)
    assert result["findings"] == [f"custodian log differs from the checkpoint at seq "
                                  f"{cp['seq']} kept by twin"]


def test_two_heads_for_one_position_is_signed_proof_of_two_histories(desk):
    cp = _checkpoint(desk)
    other = _resign(desk, {**cp, "head_hash": "f" * 64})
    result = _check(desk, [_copy(cp, "twin"), _copy(other, "ledger")])
    assert f"custodian signed two different heads for seq {cp['seq']}" in result["findings"]
    assert any("differs" in f and "ledger" in f for f in result["findings"])


def test_a_copy_not_signed_by_the_log_key_is_a_finding(desk):
    cp = _checkpoint(desk)
    forger_priv, _ = tc.generate_signing_keypair()
    payload = {k: v for k, v in cp.items() if k != "sig"}
    bad = {**payload, "sig": tc.sign(payload, forger_priv)}
    result = _check(desk, [_copy(bad, "ledger")])
    assert result["findings"] == ["checkpoint kept by ledger is not signed by the "
                                  "custodian log key"]
    assert verify_checkpoint({**cp, "seq": 0}, desk["log_key"]) is False
    assert verify_checkpoint("not a checkpoint", desk["log_key"]) is False


def test_another_chains_checkpoint_is_skipped(desk):
    result = _check(desk, [_copy(_checkpoint(desk, B))])
    assert result["copies"] == 0 and result["findings"] == []


def test_a_custodian_that_stops_checkpointing_is_a_finding(desk):
    cp = _checkpoint(desk)
    fresh = _check(desk, [_copy(cp, recorded_at=1000.0)], max_age_seconds=60, now=1030.0)
    assert fresh["findings"] == [] and fresh["stale"] is False
    late = _check(desk, [_copy(cp, recorded_at=1000.0)], max_age_seconds=60, now=1100.0)
    assert late["stale"] is True
    assert late["findings"] == ["no custodian checkpoint recorded in the last 60 seconds"]
    none = _check(desk, [], max_age_seconds=60, now=1100.0)
    assert none["stale"] is True and len(none["findings"]) == 1
    assert _check(desk, [])["stale"] is None
