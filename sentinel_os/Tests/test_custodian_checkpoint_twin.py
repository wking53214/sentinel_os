"""The customer's copy of the custodian's checkpoints, in its own twin.

Step 4. Real PostgreSQL for the twin receiver; the custodian and the
receiver both run in FastAPI TestClients, and the customer-side tools
reach them through a small router in place of the network.
"""
import os
import uuid

import psycopg2
import pytest
from fastapi.testclient import TestClient

import twin_custody as tc
import twin_probe
from twin_custodian import CustodianState, build_app as build_custodian
from Tests.test_custodian_enrollment import enroll_replica

DSN = "host=localhost dbname=iceberg user=iceberg password=iceberg"
CUSTODIAN = "http://custodian.test"
RECEIVER = "http://receiver.test"


def _pg_available() -> bool:
    try:
        psycopg2.connect(DSN + " connect_timeout=2").close()
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _pg_available(),
    reason="twin checkpoint copies need PostgreSQL (iceberg/iceberg@localhost)")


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
def setup(tmp_path, monkeypatch):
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
