"""What anyone can send the custodian is bounded, and a customer's own
requests are not crowded out by it.

The custodian put no cap on the size or number of requests, and it keeps a
record of every refused one for good, so whoever could reach it could fill its
disk. No database: the custodian is file-backed.
"""

import asyncio
import json
import os
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import twin_custodian
import twin_detector
from Tests.test_custodian_decrypt_slot import A, B, _ask, _sealed, desk  # noqa: F401
from Tests.test_custodian_enrollment import enroll_replica
from twin_custodian import BodyLimit, CustodianState, build_app, verify_audit_log
from twin_custody import CustodyError
from twin_probe import assess_custodian_log


@pytest.fixture(autouse=True)
def small_limits(monkeypatch):
    for name, value in {"MAX_BODY_BYTES": 20_000, "MAX_STATEMENT_BYTES": 50_000,
                        "REQUESTS_PER_MINUTE": 4, "REFUSALS_LOGGED_PER_HOUR": 3}.items():
        monkeypatch.setenv(f"TWIN_CUSTODIAN_{name}", str(value))


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(t=1_000_000.0)
    monkeypatch.setattr(twin_custodian, "time", SimpleNamespace(
        time=lambda: now.t, monotonic=lambda: now.t))
    return now


def _log(client, replica=None):
    got = client.get("/audit-log", params={} if replica is None else {"replica_id": replica}).json()
    assert verify_audit_log(got["events"], got["log_sign_pub"])["ok"]
    return got["events"]


def _counts(events, kind="decrypt"):
    return [e["count"] for e in events
            if e["event"] == "requests_not_logged" and e["request_event"] == kind]


def _refused(events, kind="decrypt"):
    return [e for e in events if e["event"] == kind and not e["granted"]]


def test_refusals_past_the_hourly_number_are_counted(desk, clock):  # noqa: F811
    state, client, priv = desk
    for _ in range(10):
        answer = client.post("/decrypt", json={"replica_id": A, "requester": "stranger"})
        assert answer.status_code == 403 and "missing" in answer.json()["detail"]
    events = _log(client, A)
    assert len(_refused(events)) == 3 and _counts(events) == [1]     # said at once
    size = os.path.getsize(state.log_path)
    for _ in range(50):
        client.post("/decrypt", json={"replica_id": A})
        client.get("/audit-log")
    assert os.path.getsize(state.log_path) == size
    clock.t += 3600
    events = _log(client, A)
    assert _counts(events) == [1, 56] and len(_refused(events)) == 3
    assert events[-1]["from_ts"] == events[-1]["to_ts"] == 1_000_000.0
    client.post("/decrypt", json={"replica_id": A})                  # a new hour
    events = _log(client, A)
    assert len(_refused(events)) == 4
    report = assess_custodian_log({"events": events, "log_sign_pub": state.keys["log_sign_pub"]})
    assert report["requests_not_logged"] == {"decrypt": 57} and report["findings"] == []


def test_a_flood_hides_no_other_kind_and_no_other_customer(desk):  # noqa: F811
    state, client, priv = desk
    for _ in range(10):
        client.post("/decrypt", json={"replica_id": A})
    client.post("/register-replica", json={"replica_id": A, "customer_sign_pub": "thief"})
    client.post("/decrypt", json={"replica_id": B})
    assert [e["customer_sign_pub"] for e in _refused(_log(client, A), "register_replica")] == ["thief"]
    assert len(_refused(_log(client, B))) == 1


def test_made_up_replica_ids_share_one_number(desk):  # noqa: F811
    state, client, _ = desk
    chains = len(state.heads)
    for n in range(40):
        client.post("/decrypt", json={"replica_id": f"made-up-{n}"})
    assert len(state.heads) == chains + 3 + 1                        # and the custodian's own
    assert _counts(_log(client, "")) == [1]


def test_what_the_customer_signed_for_is_always_logged(desk):  # noqa: F811
    state, client, priv = desk
    for _ in range(10):
        client.post("/decrypt", json={"replica_id": A})
    envelope, aad = _sealed(state, A, 1, b"row one")
    assert _ask(client, priv[A], envelope, aad, nonce="good").status_code == 200
    assert _ask(client, priv[A], envelope, aad, primary_id=2, nonce="bad").status_code == 422
    logged = {e.get("nonce"): e["granted"] for e in _log(client, A) if e["event"] == "decrypt"}
    assert logged["good"] is True and logged["bad"] is False


def test_repeating_a_registration_or_revocation_cannot_fill_the_log(desk):  # noqa: F811
    state, client, priv = desk
    import twin_custody as tc
    pub = state.replicas[A]
    for _ in range(10):
        assert enroll_replica(client, state, A, priv[A], pub,
                              listing=state.replicas).status_code == 200
    body = {"replica_id": A, "customer_sign_pub": pub,
            "revoke_sig": tc.sign(twin_custodian.revocation_payload(A, pub), priv[A])}
    for _ in range(10):
        assert client.post("/revoke-key", json=body).status_code == 200
    events = _log(client, A)
    assert len([e for e in events if e["event"] == "register_replica"]) == 1 + 3
    assert [e["already_retired"] for e in events if e["event"] == "revoke_key"] == [
        False, True, True, True]


def test_counts_are_logged_when_the_custodian_stops(tmp_path):
    state = CustodianState(str(tmp_path / "c"))
    with TestClient(build_app(state)) as client:
        for _ in range(9):
            client.post("/decrypt", json={"replica_id": "x"})
    with TestClient(build_app(CustodianState(str(tmp_path / "c")))) as client:
        assert _counts(_log(client)) == [1, 5]


def test_a_customers_minute_and_nobody_elses(desk, clock):  # noqa: F811
    state, client, priv = desk
    envelope, aad = _sealed(state, A, 1, b"row one")
    assert _ask(client, priv[A], envelope, aad, nonce="n0").status_code == 200
    for _ in range(20):                       # a stranger, and a replay of a captured request
        assert _ask(client, priv[B], envelope, aad, nonce="s").status_code == 403
        assert _ask(client, priv[A], envelope, aad, nonce="n0").status_code == 403
    for n in (1, 2, 3):
        assert _ask(client, priv[A], envelope, aad, nonce=f"n{n}").status_code == 200
    clock.t += 10
    over = _ask(client, priv[A], envelope, aad, nonce="n4")
    assert over.status_code == 429 and over.headers["retry-after"] == "50"
    theirs, slot = _sealed(state, B, 1, b"B's row")
    assert _ask(client, priv[B], theirs, slot, replica=B, nonce="b").status_code == 200
    clock.t += 50
    assert _ask(client, priv[A], envelope, aad, nonce="n4").status_code == 200   # nonce not spent


def test_the_detector_waits_its_turn(desk, clock, monkeypatch):  # noqa: F811
    state, client, priv = desk
    envelope, aad = _sealed(state, A, 1, b"row one")
    monkeypatch.setattr(twin_detector.httpx, "post",
                        lambda url, json=None, timeout=None: client.post("/decrypt", json=json))
    monkeypatch.setattr(twin_detector, "time", SimpleNamespace(
        sleep=lambda s: setattr(clock, "t", clock.t + s)))
    decryptor = twin_detector.OptionDDecryptor("http://custodian", A, priv[A], "audit")
    assert [decryptor.open(envelope, aad) for _ in range(9)] == [b"row one"] * 9
    monkeypatch.setattr(twin_detector.time, "sleep", lambda s: None)
    with pytest.raises(CustodyError, match="429"):       # and gives up in the end
        for _ in range(9):
            decryptor.open(envelope, aad)


@pytest.mark.parametrize("chunked", [False, True])
def test_a_body_too_large_is_refused_unread_and_counted(desk, chunked):  # noqa: F811
    state, client, _ = desk

    def send(path, size):
        body = json.dumps({"replica_id": A, "pad": "x" * size}).encode()
        return client.post(path, content=iter([body[:size // 2], body[size // 2:]]) if chunked
                           else body, headers={"content-type": "application/json"}).status_code
    assert send("/decrypt", 10_000) == 403 and send("/decrypt", 30_000) == 413
    assert send("/sign-statement", 30_000) == 403 and send("/sign-statement", 60_000) == 413
    for _ in range(10):
        assert send("/revoke-key", 30_000) == 413
    events = _log(client, "")
    assert [e["path"] for e in _refused(events, "request_too_large")] == [
        "/decrypt", "/sign-statement", "/revoke-key"]
    assert _counts(events, "request_too_large") == [1]


def test_bodies_received_at_one_time_are_bounded(tmp_path):
    state = CustodianState(str(tmp_path / "c"))

    async def reads_all(scope, receive, send):
        while (await receive()).get("more_body"):
            await asyncio.sleep(0)
        await scope["hold"].wait()

    async def run():
        limit, hold = BodyLimit(reads_all, state), asyncio.Event()
        scope = {"type": "http", "path": "/sign-statement", "headers": [], "hold": hold}

        async def receive():
            return {"type": "http.request", "body": b"x" * 50_000, "more_body": False}
        held = [asyncio.create_task(limit(scope, receive, None)) for _ in range(4)]
        await asyncio.sleep(0.01)
        with pytest.raises(twin_custodian.HTTPException) as refused:
            await limit(scope, receive, None)
        assert refused.value.status_code == 503 and limit.in_flight == 200_000
        hold.set()
        await asyncio.gather(*held)
        await limit(scope, receive, None)
        assert limit.in_flight == 0
    asyncio.run(run())


@pytest.mark.parametrize("value", ["0", "-5", "many", "1.5"])
def test_a_limit_that_is_not_a_number_stops_the_start(tmp_path, monkeypatch, value):
    monkeypatch.setenv("TWIN_CUSTODIAN_MAX_BODY_BYTES", value)
    with pytest.raises(ValueError, match="TWIN_CUSTODIAN_MAX_BODY_BYTES"):
        CustodianState(str(tmp_path / "c"))
