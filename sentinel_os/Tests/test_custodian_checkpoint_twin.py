"""The customer's copy of the custodian's checkpoints, in its own twin.

Step 4. Real PostgreSQL for the twin receiver; the custodian and the
receiver both run in FastAPI TestClients, and the customer-side tools
reach them through a small router in place of the network.

Step 5: the probe reads the copies kept on both sides, the customer's twin
and Sentinel's ledger, and holds the custodian's log to all of them.
"""
import os
import uuid

import pytest
from fastapi.testclient import TestClient

import twin_custody as tc
import twin_probe
from twin_custodian import CustodianState, build_app as build_custodian, checkpoint_payload
from Tests.test_custodian_enrollment import enroll_replica
from Tests.test_floor_policy import marked_ledger  # noqa: F401  (marked_ledger: fixture)

DSN = "host=localhost dbname=iceberg user=iceberg password=iceberg"
CUSTODIAN = "http://custodian.test"
RECEIVER = "http://receiver.test"


class Router:
    """httpx.get/post for the customer-side tools, served by TestClients."""

    def __init__(self, **clients):
        self.clients = clients

    def _client(self, url):
        for base, client in self.clients.items():
            if url.startswith(base):
                return client, url[len(base):]
        raise AssertionError(f"no route for {url}")

    def get(self, url, params=None, headers=None, timeout=None):
        client, path = self._client(url)
        return client.get(path, params=params, headers=headers)

    def post(self, url, json=None, headers=None, timeout=None):
        client, path = self._client(url)
        return client.post(path, json=json, headers=headers)


@pytest.fixture
def setup(tmp_path, monkeypatch, test_ledger):
    """`test_ledger` (Tests/conftest.py) is asked for only so this suite
    needs PostgreSQL the way every ledger suite does: the twin receiver
    keeps its tables in the same database."""
    from twin_receiver import build_app as build_receiver

    rid = f"cp-{uuid.uuid4().hex[:10]}"
    priv, pub = tc.generate_signing_keypair()
    receiver = TestClient(build_receiver(DSN, site="test", pinned_customer_keys={rid: pub}))
    secret = os.environ["TWIN_RECEIVER_REGISTRATION_SECRET"]
    resp = receiver.post(f"/replica/{rid}/register",
                         headers={"Authorization": "Bearer " + secret},
                         json=tc.make_registration(rid, priv, pub, read_token="read-tok"))
    assert resp.status_code == 200, resp.text
    state = CustodianState(str(tmp_path / "custodian"))
    custodian = TestClient(build_custodian(state))
    assert enroll_replica(custodian, state, rid, priv, pub).status_code == 200
    router = Router(**{CUSTODIAN: custodian, RECEIVER: receiver})
    monkeypatch.setattr(twin_probe, "httpx", router)
    return {"rid": rid, "priv": priv, "pub": pub, "state": state, "custodian": custodian,
            "receiver": receiver, "log_key": state.keys["log_sign_pub"], "tmp": tmp_path}


def _custody_events(s):
    body = s["receiver"].get(f"/replica/{s['rid']}/custody-log",
                             headers={"Authorization": "Bearer read-tok"}).json()
    return body["events"]


def test_a_checkpoint_kept_in_the_twin_reads_back_whole_and_signed(setup):
    s = setup
    cp = twin_probe.fetch_checkpoint(CUSTODIAN, s["rid"], s["log_key"])
    twin_probe.keep_checkpoint_in_twin(RECEIVER, s["rid"], "tok", s["priv"], cp)
    events = [e for e in _custody_events(s) if e["event"] == twin_probe.CHECKPOINT_EVENT]
    assert len(events) == 1 and events[0]["detail"] == cp
    assert events[0]["signer_pub"] == s["pub"]
    assert twin_probe.verify_custody_log(RECEIVER, s["rid"], "read-tok")["ok"] is True


def test_a_checkpoint_the_pinned_key_did_not_sign_is_refused(setup):
    s = setup
    other = tc.generate_signing_keypair()[1]
    with pytest.raises(ValueError):
        twin_probe.fetch_checkpoint(CUSTODIAN, s["rid"], other)


def test_the_command_keeps_a_copy_in_the_twin(setup, capsys):
    import importlib.util
    s = setup
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        "record_custodian_checkpoint", os.path.join(here, "scripts",
                                                    "record_custodian_checkpoint.py"))
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    token, key = s["tmp"] / "ship.tok", s["tmp"] / "customer.key"
    token.write_text("tok\n")
    key.write_text(s["priv"] + "\n")
    common = ["--custodian-url", CUSTODIAN, "--replica-id", s["rid"]]
    assert script.main(["--into", "twin", *common, "--custodian-log-key", s["log_key"],
                        "--receiver-url", RECEIVER, "--ship-token-file", str(token),
                        "--sign-key-file", str(key)]) == 0
    assert [e["event"] for e in _custody_events(s)].count(twin_probe.CHECKPOINT_EVENT) == 1
    wrong = tc.generate_signing_keypair()[1]
    assert script.main(["--into", "twin", *common, "--custodian-log-key", wrong,
                        "--receiver-url", RECEIVER, "--ship-token-file", str(token),
                        "--sign-key-file", str(key)]) == 2
    with pytest.raises(SystemExit):
        script.main(["--into", "twin", *common, "--custodian-log-key", s["log_key"]])
    capsys.readouterr()


# ---------------------------------------------------------------- step 5


def _keep_both(s, ledger):
    cp = twin_probe.fetch_checkpoint(CUSTODIAN, s["rid"], s["log_key"])
    twin_probe.keep_checkpoint_in_twin(RECEIVER, s["rid"], "tok", s["priv"], cp)
    ledger.record_custodian_checkpoint(cp, s["log_key"], "sentinel-ops:test")
    return cp


def _attest(s, **kw):
    copies = (twin_probe.twin_checkpoint_copies(RECEIVER, s["rid"], "read-tok")
              + twin_probe.ledger_checkpoint_copies(DSN, s["rid"]))
    return twin_probe.custodian_attestation(CUSTODIAN, s["rid"], s["log_key"], s["pub"],
                                            checkpoint_copies=copies, **kw)


def _restart_custodian(s, keep_lines):
    """The custodian's operator edits its own log file and restarts."""
    path = s["state"].log_path
    with open(path) as fh:
        lines = [ln for ln in fh if ln.strip()]
    with open(path, "w") as fh:
        fh.writelines(lines[:keep_lines])
    state = CustodianState(s["state"].home)
    twin_probe.httpx.clients[CUSTODIAN] = TestClient(build_custodian(state))
    return state


def test_an_honest_custodian_passes_with_copies_on_both_sides(setup, marked_ledger):  # noqa: F811
    s = setup
    _keep_both(s, marked_ledger)
    s["custodian"].post("/decrypt", json={"replica_id": s["rid"]})     # the log grows
    report = _attest(s, checkpoint_max_age=3600)
    assert report["findings"] == []
    assert report["checkpoints"]["copies"] == 2 and report["checkpoints"]["stale"] is False


def test_a_custodian_that_shortens_its_log_is_caught(setup, marked_ledger):  # noqa: F811
    """N1. The custodian grants a request, then deletes the record of it and
    restarts. Its log still verifies under its own key; the copies do not
    let it pass."""
    s = setup
    s["custodian"].post("/decrypt", json={"replica_id": s["rid"]})
    cp = _keep_both(s, marked_ledger)
    _restart_custodian(s, keep_lines=cp["seq"] - 1)
    report = _attest(s)
    assert report["log_verified"]["ok"] is True
    assert sorted(report["findings"]) == [
        f"custodian log is shorter than the checkpoint at seq {cp['seq']} kept by ledger",
        f"custodian log is shorter than the checkpoint at seq {cp['seq']} kept by twin"]


def test_a_custodian_that_shows_two_histories_is_caught(setup, marked_ledger):  # noqa: F811
    """Split view: the custodian hands Sentinel's side a checkpoint of a
    history the customer never saw. Its own signature on both is the proof."""
    s = setup
    cp = twin_probe.fetch_checkpoint(CUSTODIAN, s["rid"], s["log_key"])
    twin_probe.keep_checkpoint_in_twin(RECEIVER, s["rid"], "tok", s["priv"], cp)
    payload = checkpoint_payload(cp["chain"], cp["seq"], "d" * 64, cp["issued_at"])
    fork = {**payload, "sig": tc.sign(payload, s["state"].keys["log_sign_priv"])}
    marked_ledger.record_custodian_checkpoint(fork, s["log_key"], "sentinel-ops:test")
    report = _attest(s)
    assert f"custodian signed two different heads for seq {cp['seq']}" in report["findings"]
    assert (f"custodian log differs from the checkpoint at seq {cp['seq']} kept by ledger"
            in report["findings"])


def test_without_copies_or_an_age_limit_nothing_changes(setup, marked_ledger):  # noqa: F811
    s = setup
    report = twin_probe.custodian_attestation(CUSTODIAN, s["rid"], s["log_key"], s["pub"])
    assert report["checkpoints"] is None and report["findings"] == []
    empty = _attest(s)
    assert empty["checkpoints"]["copies"] == 0 and empty["findings"] == []
    late = _attest(s, checkpoint_max_age=60)
    assert late["findings"] == ["no custodian checkpoint recorded in the last 60 seconds"]
