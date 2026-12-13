"""The customer's own key declaration, and probe checks production cannot skip.

Gate 2, second pull request (APPLY_customer_key_declaration.md). The
custodian's operator can revoke a customer's key and register one of its
own, and a custodian can register a key that was never the customer's from
the start. The custodian's own rules cannot stop an operator who runs other
code, so the check is made from outside: the customer signs, with a
declaration key it keeps offline, the full list of keys it has authorized
for its replica and the ones it has retired, and keeps that list in its own
twin. The probe holds the custodian's log to it.

In a production profile the probe refuses to report conformant unless the
customer's own inputs were supplied, and every report states its profile
and splits what it proves ("cannot secretly change the record") from what
is trusted by design ("cannot read").

No database and no network: the custodian runs in a FastAPI TestClient and
the twin's custody log is a list of events shaped as the receiver serves it.

Run: pytest Tests/test_customer_key_declaration.py -q
"""
import pytest
from fastapi.testclient import TestClient

import twin_custody as tc
import twin_probe
from twin_custodian import OPERATOR_SECRET_ENV, CustodianState, build_app, rotation_payload
from twin_probe import (CHECKPOINT_EVENT, DECLARATION_EVENT, assess_custodian_log,
                        assess_key_declaration, declaration_event_body, key_declaration_detail)
from Tests.test_custodian_enrollment import enroll_replica

REPLICA = "replica-declaration"
CUSTODIAN = "http://custodian.test"
RECEIVER = "http://twin.test"
SECRET = "custodian-operator-test-secret"


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.delenv("FORTRESS_ENV", raising=False)
    state = CustodianState(str(tmp_path / "custodian"))
    client = TestClient(build_app(state))
    priv, pub = tc.generate_signing_keypair()
    decl_priv, decl_pub = tc.generate_signing_keypair()
    assert enroll_replica(client, state, REPLICA, priv, pub).status_code == 200
    return {"state": state, "client": client, "priv": priv, "pub": pub,
            "decl_priv": decl_priv, "decl_pub": decl_pub,
            "log_key": state.keys["log_sign_pub"], "twin": []}


def _keep(desk, event, body_or_detail, signer_priv=None):
    """Append one event to the fake twin custody log, shaped as served."""
    if event == DECLARATION_EVENT:
        body = body_or_detail
    else:
        content = {"replica_id": REPLICA, "event": event, "detail": body_or_detail,
                   "actor": "customer"}
        body = {"event": event, "detail": body_or_detail, "actor": "customer",
                "signer_pub": tc.signing_pub_of(signer_priv),
                "signature": tc.sign(content, signer_priv)}
    desk["twin"].append({**body, "seq": len(desk["twin"]) + 1,
                         "at": "2026-12-13T09:00:00+00:00"})


def _declare(desk, version, authorized, retired=(), priv=None):
    detail = key_declaration_detail(version, authorized, retired)
    _keep(desk, DECLARATION_EVENT,
          declaration_event_body(REPLICA, detail, priv or desk["decl_priv"]))


def _log(desk):
    return desk["client"].get("/audit-log", params={"replica_id": REPLICA}).json()


def _assess(desk, **override):
    decl = assess_key_declaration(desk["twin"], REPLICA, desk["decl_pub"])
    args = dict(pinned_log_sign_pub=desk["log_key"], key_declaration=decl)
    args.update(override)
    return assess_custodian_log(_log(desk), **args)


def _operator_swaps_in(desk, monkeypatch):
    monkeypatch.setenv(OPERATOR_SECRET_ENV, SECRET)
    desk["client"].post("/revoke-key", json={"replica_id": REPLICA,
                                             "customer_sign_pub": desk["pub"]},
                        headers={"Authorization": f"Bearer {SECRET}"})
    rogue_priv, rogue_pub = tc.generate_signing_keypair()
    assert enroll_replica(desk["client"], desk["state"], REPLICA,
                          rogue_priv, rogue_pub).status_code == 200
    return rogue_pub


# --- (a) the customer's key declaration --------------------------------------

def test_1_an_honest_customer_whose_keys_match_its_declaration_is_clean(desk):
    _declare(desk, 1, [desk["pub"]])
    report = _assess(desk)
    assert report["findings"] == []
    assert report["key_declaration"]["version"] == 1
    assert report["key_declaration"]["undeclared_registrations"] == []
    assert report["key_declaration"]["active_key_retired"] is False


def test_2_the_operators_key_swap_is_a_finding_naming_the_undeclared_key(desk, monkeypatch):
    _declare(desk, 1, [desk["pub"]])
    rogue_pub = _operator_swaps_in(desk, monkeypatch)
    report = _assess(desk)
    undeclared = report["key_declaration"]["undeclared_registrations"]
    assert [u["fingerprint"] for u in undeclared] == [tc.fingerprint(rogue_pub)]
    assert any("never declared" in f and tc.fingerprint(rogue_pub) in f
               for f in report["findings"])


def test_3_a_fake_first_key_is_a_finding(tmp_path, monkeypatch):
    monkeypatch.delenv("FORTRESS_ENV", raising=False)
    state = CustodianState(str(tmp_path / "custodian"))
    client = TestClient(build_app(state))
    real_priv, real_pub = tc.generate_signing_keypair()
    fake_priv, fake_pub = tc.generate_signing_keypair()
    decl_priv, decl_pub = tc.generate_signing_keypair()
    assert enroll_replica(client, state, REPLICA, fake_priv, fake_pub).status_code == 200
    twin = [{**declaration_event_body(REPLICA, key_declaration_detail(1, [real_pub]), decl_priv),
             "seq": 1}]
    decl = assess_key_declaration(twin, REPLICA, decl_pub)
    body = client.get("/audit-log", params={"replica_id": REPLICA}).json()
    report = assess_custodian_log(body, state.keys["log_sign_pub"], key_declaration=decl)
    assert [u["fingerprint"] for u in report["key_declaration"]["undeclared_registrations"]] \
        == [tc.fingerprint(fake_pub)]
    assert any("never declared" in f for f in report["findings"])


def test_4_an_honest_rotation_stays_clean(desk):
    new_priv, new_pub = tc.generate_signing_keypair()
    prev_sig = tc.sign(rotation_payload(REPLICA, desk["pub"], new_pub), desk["priv"])
    assert enroll_replica(desk["client"], desk["state"], REPLICA, new_priv, new_pub,
                          prev_sig=prev_sig).status_code == 200
    _declare(desk, 1, [desk["pub"]])
    _declare(desk, 2, [desk["pub"], new_pub], retired=[desk["pub"]])
    report = _assess(desk)
    assert report["findings"] == [] and report["key_declaration"]["version"] == 2
    # the single-key check (no declaration) still flags the customer's own old key
    without = _assess(desk, key_declaration=None, customer_sign_pub=new_pub)
    assert without["foreign_registrations"]


def test_5_a_declaration_not_signed_by_the_pinned_key_is_ignored(desk, monkeypatch):
    _declare(desk, 1, [desk["pub"]])
    rogue_pub = _operator_swaps_in(desk, monkeypatch)
    # whoever holds the ship token adds a declaration of its own, version 2
    other_priv, _ = tc.generate_signing_keypair()
    _declare(desk, 2, [desk["pub"], rogue_pub], priv=other_priv)
    report = _assess(desk)
    assert report["key_declaration"]["version"] == 1
    assert report["key_declaration"]["ignored"] == [2]
    assert any("never declared" in f for f in report["findings"])


def test_5b_a_replayed_older_declaration_changes_nothing(desk):
    new_pub = tc.generate_signing_keypair()[1]
    _declare(desk, 1, [desk["pub"]])
    _declare(desk, 2, [desk["pub"], new_pub], retired=[desk["pub"]])
    desk["twin"].append({**desk["twin"][0], "seq": 3})   # version 1, re-sent as is
    decl = assess_key_declaration(desk["twin"], REPLICA, desk["decl_pub"])
    assert decl["version"] == 2 and decl["stale"] == [3] and decl["findings"] == []


def test_5c_two_different_declarations_for_one_version_are_a_finding(desk):
    _declare(desk, 1, [desk["pub"]])
    _declare(desk, 1, [desk["pub"], tc.generate_signing_keypair()[1]])
    decl = assess_key_declaration(desk["twin"], REPLICA, desk["decl_pub"])
    assert any("two different declarations" in f for f in decl["findings"])


def test_5c2_two_different_old_declarations_after_a_newer_one_are_a_finding(desk):
    _declare(desk, 2, [desk["pub"]])
    _declare(desk, 1, [desk["pub"]])
    _declare(desk, 1, [desk["pub"], tc.generate_signing_keypair()[1]])
    decl = assess_key_declaration(desk["twin"], REPLICA, desk["decl_pub"])
    assert decl["version"] == 2 and decl["stale"] == [2, 3]
    assert any("two different declarations signed for version 1" in f for f in decl["findings"])


def test_5d_a_pinned_declaration_key_with_no_declaration_is_a_finding(desk):
    decl = assess_key_declaration(desk["twin"], REPLICA, desk["decl_pub"])
    assert decl["declaration"] is None
    assert any("no customer key declaration" in f for f in decl["findings"])
    assert any("no customer key declaration" in f for f in _assess(desk)["findings"])


def test_5e_a_declaration_for_another_replica_is_ignored(desk):
    detail = key_declaration_detail(1, [desk["pub"]])
    desk["twin"].append({**declaration_event_body("another-replica", detail, desk["decl_priv"]),
                         "seq": 1})
    decl = assess_key_declaration(desk["twin"], REPLICA, desk["decl_pub"])
    assert decl["declaration"] is None and decl["ignored"] == [1]


def test_6_the_custodian_keeping_a_retired_key_active_is_a_finding(desk):
    new_pub = tc.generate_signing_keypair()[1]
    # the customer retired its key and authorized a new one; the custodian never moved
    _declare(desk, 1, [desk["pub"], new_pub], retired=[desk["pub"]])
    report = _assess(desk)
    assert report["key_declaration"]["active_key_retired"] is True
    assert any("retired" in f for f in report["findings"])


def test_6b_a_revoked_key_is_not_active(desk, monkeypatch):
    monkeypatch.setenv(OPERATOR_SECRET_ENV, SECRET)
    desk["client"].post("/revoke-key", json={"replica_id": REPLICA,
                                             "customer_sign_pub": desk["pub"]},
                        headers={"Authorization": f"Bearer {SECRET}"})
    _declare(desk, 1, [desk["pub"]], retired=[desk["pub"]])
    report = _assess(desk)
    assert report["key_declaration"]["active_key"] is None
    assert report["findings"] == []


@pytest.mark.parametrize("bad", [
    dict(version=0, authorized=["k"]),
    dict(version=True, authorized=["k"]),
    dict(version=1, authorized=[]),
    dict(version=1, authorized=["k", "k"]),
    dict(version=1, authorized=["k"], retired=["other"]),
])
def test_a_malformed_declaration_is_refused_when_made(bad):
    with pytest.raises(ValueError):
        key_declaration_detail(bad["version"], bad["authorized"], bad.get("retired", ()))


# --- (b) production cannot skip the customer's inputs, (c) two claims --------

def _wire(desk, monkeypatch, copies_in_twin=True):
    """Route the probe's reads to the TestClient custodian and the fake twin."""
    if copies_in_twin:
        checkpoint = desk["client"].get("/checkpoint", params={"replica_id": REPLICA}).json()
        _keep(desk, CHECKPOINT_EVENT, checkpoint["checkpoint"], desk["priv"])

    class _Served:
        def __init__(self, body):
            self._body = body

        def raise_for_status(self):
            return None

        def json(self):
            return self._body

    def fake_get(url, params=None, headers=None, timeout=None):
        if url.startswith(CUSTODIAN):
            return desk["client"].get(url.removeprefix(CUSTODIAN), params=params)
        assert url == f"{RECEIVER}/replica/{REPLICA}/custody-log"
        return _Served({"events": desk["twin"]})

    monkeypatch.setattr(twin_probe.httpx, "get", fake_get)
    monkeypatch.setattr(twin_probe, "detect", lambda *a, **k: {"verdict": "CLEAN"})
    monkeypatch.setattr(twin_probe, "verify_custody_log", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(twin_probe, "ledger_checkpoint_copies", lambda *a, **k: [])


def _probe(desk, **kw):
    args = dict(receiver_url=RECEIVER, replica_id=REPLICA, feed_dsn="unused",
                submission_record=None, sla_seconds=None, key_file=None,
                custodian_url=CUSTODIAN, sign_key_file=None, requester="probe",
                custodian_log_key=desk["log_key"], declaration_key=desk["decl_pub"])
    args.update(kw)
    return twin_probe.run_probe(**args)


def test_7_production_with_every_input_and_nothing_wrong_is_conformant(desk, monkeypatch):
    _declare(desk, 1, [desk["pub"]])
    _wire(desk, monkeypatch)
    report = _probe(desk, production=True)
    assert report["profile"] == "production" and report["missing_inputs"] == []
    assert report["conformant"] is True


@pytest.mark.parametrize("drop,named", [
    ("declaration_key", "--declaration-key"),
    ("custodian_log_key", "--custodian-log-key"),
    ("copies", "checkpoint"),
])
def test_8_production_missing_a_customer_input_is_not_conformant(desk, monkeypatch, drop, named):
    _declare(desk, 1, [desk["pub"]])
    _wire(desk, monkeypatch, copies_in_twin=(drop != "copies"))
    report = _probe(desk, production=True, **({drop: None} if drop != "copies" else {}))
    assert report["conformant"] is False
    assert any(named in m for m in report["missing_inputs"])


def test_8a_a_checkpoint_copy_that_verifies_nothing_does_not_count(desk, monkeypatch):
    """Whoever holds the ship token can keep any detail under the checkpoint
    event; a copy for another chain is skipped by the check, so it is not a
    kept copy."""
    _declare(desk, 1, [desk["pub"]])
    _wire(desk, monkeypatch, copies_in_twin=False)
    other_priv, _ = tc.generate_signing_keypair()
    _keep(desk, CHECKPOINT_EVENT, {"chain": "another-replica"}, other_priv)
    report = _probe(desk, production=True)
    assert report["custodian"]["checkpoints"]["copies"] == 0
    assert report["conformant"] is False
    assert any("checkpoint" in m for m in report["missing_inputs"])


def test_8b_production_with_no_custody_model_is_not_conformant(desk, monkeypatch):
    _wire(desk, monkeypatch, copies_in_twin=False)
    report = _probe(desk, production=True, custodian_url=None, custodian_log_key=None,
                    declaration_key=None)
    assert report["conformant"] is False
    assert any("custody model" in m for m in report["missing_inputs"])


def test_8c_the_production_switch_turns_on_the_profile(desk, monkeypatch):
    _wire(desk, monkeypatch, copies_in_twin=False)
    monkeypatch.setenv("FORTRESS_ENV", "production")
    report = _probe(desk, declaration_key=None)
    assert report["profile"] == "production" and report["conformant"] is False


def test_9_outside_production_the_verdict_is_as_before(desk, monkeypatch):
    _wire(desk, monkeypatch, copies_in_twin=False)
    report = _probe(desk, declaration_key=None, custodian_log_key=None)
    assert report["profile"] == "development"
    assert report["conformant"] is True          # as today: missing inputs are listed only
    assert report["missing_inputs"]


def test_10_the_report_splits_what_is_proven_from_what_is_trusted(desk, monkeypatch):
    _declare(desk, 1, [desk["pub"]])
    _wire(desk, monkeypatch)
    claims = _probe(desk, production=True)["claims"]
    change = claims["cannot_secretly_change_the_record"]
    read = claims["cannot_read"]
    assert change["basis"] == "proven by the checks in this report"
    assert change["result"] == "holds" and change["checks_not_run"] == []
    assert read["basis"] == "trusted by design, detection only"
    assert "custodian holds the decryption key" in read["statement"]


def test_10b_a_finding_means_the_record_claim_is_not_shown(desk, monkeypatch):
    _declare(desk, 1, [desk["pub"]])
    _operator_swaps_in(desk, monkeypatch)
    _wire(desk, monkeypatch)
    report = _probe(desk, production=True)
    assert report["conformant"] is False
    assert report["claims"]["cannot_secretly_change_the_record"]["result"] == "not shown"


def test_10c_unrun_checks_leave_the_record_claim_partly_shown(desk, monkeypatch):
    _wire(desk, monkeypatch, copies_in_twin=False)
    claims = _probe(desk, declaration_key=None)["claims"]
    change = claims["cannot_secretly_change_the_record"]
    assert change["result"] == "partly shown" and change["checks_not_run"]


def test_10d_model_a_says_who_holds_the_key(desk, monkeypatch, tmp_path):
    _wire(desk, monkeypatch, copies_in_twin=False)
    monkeypatch.setattr(twin_probe, "OptionADecryptor", lambda key: None)
    key = tmp_path / "customer.key"
    key.write_text("unused")
    claims = _probe(desk, key_file=str(key), custodian_url=None)["claims"]
    assert claims["cannot_read"]["custody_model"] == "A"
    assert "customer holds the decryption key" in claims["cannot_read"]["statement"]


def test_the_command_line_takes_the_new_inputs(monkeypatch):
    seen = {}
    monkeypatch.setattr(twin_probe, "run_probe",
                        lambda *a, **k: seen.update(k) or {"conformant": True})
    monkeypatch.setattr("sys.argv", ["twin_probe.py", "--receiver-url", RECEIVER,
                                     "--replica-id", REPLICA, "--feed-dsn", "x",
                                     "--declaration-key", "PUB", "--production"])
    with pytest.raises(SystemExit) as stop:
        twin_probe.main()
    assert stop.value.code == 0
    assert seen["declaration_key"] == "PUB" and seen["production"] is True
