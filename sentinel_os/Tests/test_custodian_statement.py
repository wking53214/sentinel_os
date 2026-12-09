"""The custodian signs an Equal Footing Statement only from the customer's
sealed replica, and only when the customer asks.

No database and no network: the custodian app runs in a FastAPI TestClient
over a temporary home, and the replica entries are sealed here the way
twin_shipper seals them (canonical JSON of the row, AAD naming its slot).
The rows come from the chain-sealed Record used by the replay attack tests.

Run: pytest Tests/test_custodian_statement.py -q
"""
import copy
import json
import os
import stat

import pytest
from fastapi.testclient import TestClient

import equal_footing as ef
import twin_custody as tc
from regulatory_cassettes import binding_precedent as bp
from Tests.test_precedent_replay_attacks import MIDDLE, PROFILE, STRONG, Record, _seal
from Tests.test_custodian_enrollment import enroll_replica
from twin_custodian import (CustodianState, build_app, statement_authorization,
                            statement_reply_aad, verify_audit_log)

REPLICA = "replica-acme"
REQUESTER = "acme_lending/compliance"


@pytest.fixture
def desk(tmp_path):
    """A custodian, a registered customer, and a record with one approval
    and one unexplained denial (the statement's subject)."""
    state = CustodianState(str(tmp_path / "custodian"))
    client = TestClient(build_app(state))
    customer_priv, customer_pub = tc.generate_signing_keypair()
    assert enroll_replica(client, state, REPLICA, customer_priv, customer_pub).status_code == 200
    record = Record()
    record.decide(MIDDLE, "approve")
    assert record.decide(STRONG, "deny")["status"] == bp.STATUS_BREAK_UNEXPLAINED
    keys = client.get("/public-keys").json()
    reply_priv, reply_pub = tc.generate_recipient_keypair()
    return {"state": state, "client": client, "customer": customer_priv, "record": record,
            "recipient": keys["recipient_pub"], "statement_pub": keys["statement_sign_pub"],
            "reply_priv": reply_priv, "reply_pub": reply_pub}


def _entries(rows, recipient_pub):
    return [{"primary_id": row["id"], "current_hash": row["current_hash"],
             "envelope": tc.seal(tc.canonical_json(row), recipient_pub,
                                 {"replica_id": REPLICA, "primary_id": row["id"],
                                  "current_hash": row["current_hash"]})}
            for row in rows]


def _request(desk, rows=None, lens=None, nonce="n-1", signer=None, decision=None):
    record = desk["record"]
    rows = record.rows if rows is None else rows
    entries = _entries(rows, desk["recipient"])
    lens = record.spec if lens is None else lens
    decision = record.rows[-1]["current_hash"] if decision is None else decision
    signed = statement_authorization(REPLICA, REQUESTER, nonce, decision, lens, entries,
                                     desk["reply_pub"])
    return {"replica_id": REPLICA, "requester": REQUESTER, "nonce": nonce,
            "decision_hash": decision, "lens": lens, "entries": entries,
            "reply_pub": desk["reply_pub"], "auth_sig": tc.sign(signed, signer or desk["customer"])}


def _opened(desk, made, body):
    """The statement, opened with the customer's reply key in its slot."""
    return json.loads(tc.open_envelope(made.json()["sealed_statement"], desk["reply_priv"],
                                       statement_reply_aad(REPLICA, body["decision_hash"],
                                                           body["nonce"])))


def _log(desk):
    return desk["client"].get("/audit-log", params={"replica_id": REPLICA}).json()["events"]


def test_a_customer_signed_request_over_its_replica_gets_a_statement_anyone_can_check(desk):
    body = _request(desk)
    made = desk["client"].post("/sign-statement", json=body)
    assert made.status_code == 200, made.text
    statement, pub = _opened(desk, made, body), made.json()["statement_sign_pub"]
    assert pub == desk["statement_pub"]
    record = desk["record"]
    assert statement["footing"]["status"] == bp.STATUS_BREAK_UNEXPLAINED
    # the borrower or a regulator checks it with the custodian's pinned key
    assert ef.verify_statement(statement, record.rows, record.profile, record.content_hash,
                               pub, lens_identity=record.identity) == {"ok": True, "problems": []}
    [granted] = [e for e in _log(desk) if e["event"] == "sign_statement"]
    assert granted["granted"] is True and granted["lens_identity"] == record.identity
    log = desk["client"].get("/audit-log").json()
    assert verify_audit_log(log["events"], log["log_sign_pub"])["ok"] is True


def test_the_statement_key_is_the_custodians_own_and_not_its_log_key(desk):
    keys = desk["client"].get("/public-keys").json()
    assert keys["statement_sign_pub"] != keys["log_sign_pub"]
    mode = stat.S_IMODE(os.stat(desk["state"].keys_path).st_mode)
    assert mode == 0o600


def test_an_older_custodian_home_gains_a_statement_key_and_keeps_its_others(tmp_path):
    home = tmp_path / "older"
    first = CustodianState(str(home))
    older = {k: v for k, v in first.keys.items() if not k.startswith("statement_")}
    with open(first.keys_path, "w") as fh:
        json.dump(older, fh)
    again = CustodianState(str(home))
    assert {k: again.keys[k] for k in older} == older
    assert again.keys["statement_sign_pub"]
    assert stat.S_IMODE(os.stat(again.keys_path).st_mode) == 0o600


@pytest.mark.parametrize("change, why", [
    (lambda desk, body: body.update(auth_sig=tc.sign({"x": 1}, desk["customer"])),
     "signature invalid"),
    (lambda desk, body: body.update(
        auth_sig=_request(desk, signer=tc.generate_signing_keypair()[0])["auth_sig"]),
     "signature invalid"),
    (lambda desk, body: body.update(requester="someone_else"), "signature invalid"),
    (lambda desk, body: body.update(decision_hash=desk["record"].rows[1]["current_hash"]),
     "signature invalid"),
    (lambda desk, body: body.update(replica_id="replica-unknown"), "not registered"),
    (lambda desk, body: body.pop("auth_sig"), "missing"),
])
def test_only_the_customer_may_ask_and_only_for_what_it_signed(desk, change, why):
    body = _request(desk)
    change(desk, body)
    refused = desk["client"].post("/sign-statement", json=body)
    assert refused.status_code == 403 and why in refused.json()["detail"]
    assert [e["granted"] for e in _log(desk) if e["event"] == "sign_statement"] in ([False], [])


def test_entries_swapped_after_the_customer_signed_are_refused(desk):
    body = _request(desk)
    body["entries"] = _entries(desk["record"].rows[:-1], desk["recipient"])
    assert desk["client"].post("/sign-statement", json=body).status_code == 403


def test_a_nonce_is_used_once(desk):
    assert desk["client"].post("/sign-statement", json=_request(desk)).status_code == 200
    again = desk["client"].post("/sign-statement", json=_request(desk))
    assert again.status_code == 403 and "nonce replay" in again.json()["detail"]


def _refused(desk, **request):
    made = desk["client"].post("/sign-statement", json=_request(desk, **request))
    assert made.status_code == 422, made.text
    [event] = [e for e in _log(desk) if e["event"] == "sign_statement"]
    assert event["granted"] is False
    return made.json()["detail"]


def test_a_selection_of_the_replica_is_refused(desk):
    rows = desk["record"].rows
    assert "does not link" in _refused(desk, rows=rows[1:])


def test_a_row_altered_inside_its_envelope_is_refused(desk):
    rows = copy.deepcopy(desk["record"].rows)
    rows[-1]["decision_output"][bp.OUTPUT_KEY][desk["record"].identity]["status"] = (
        bp.STATUS_CONSISTENT)
    assert "hash does not recompute" in _refused(desk, rows=rows)


def test_the_custodian_vouches_for_the_rows_it_is_given_not_for_the_true_history(desk):
    """The custodian does not know the true history; the customer's witness
    does. If the rows the customer submits were rewritten and re-sealed so
    that the denial reads as reviewed (on a lens with no roster a listed
    reason and a name are a valid sign-off), the rows chain and replay, and
    the custodian signs what they say. That statement then fails against
    the true record, which is where a rewrite is caught. The custodian's
    part is that only the holder of the replica's registered key can submit
    rows, signed over their digest. Registration is unauthenticated in this
    reference implementation, so that holds only while no one else can
    register a key for the replica."""
    record = desk["record"]
    rows = copy.deepcopy(record.rows)
    record.entry(rows, -1).update(status=bp.STATUS_BREAK_ACKNOWLEDGED,
                                  reason="fraud_indicator", reviewer="r.alvarez")
    rewritten = _seal(rows)
    body = _request(desk, rows=rewritten, decision=rewritten[-1]["current_hash"])
    made = desk["client"].post("/sign-statement", json=body)
    assert made.status_code == 200
    statement = _opened(desk, made, body)
    assert ef.verify_statement(statement, rewritten, record.profile, record.content_hash,
                               desk["statement_pub"], lens_identity=record.identity)["ok"]
    against_truth = ef.verify_statement(statement, record.rows, record.profile,
                                        record.content_hash, desk["statement_pub"],
                                        lens_identity=record.identity)
    assert against_truth["ok"] is False


def test_a_lens_the_chain_did_not_insert_is_refused(desk):
    other = dict(desk["record"].spec, profile=dict(PROFILE, pool_limit=999))
    assert "does not insert lens" in _refused(desk, lens=other)


def test_a_lens_missing_a_part_is_refused(desk):
    lens = {k: v for k, v in desk["record"].spec.items() if k != "authority"}
    assert "missing ['authority']" in _refused(desk, lens=lens)


def test_an_envelope_that_does_not_open_in_its_slot_is_refused(desk):
    body = _request(desk)
    body["entries"][0]["current_hash"] = desk["record"].rows[1]["current_hash"]
    body["auth_sig"] = tc.sign(statement_authorization(
        REPLICA, REQUESTER, body["nonce"], body["decision_hash"], body["lens"],
        body["entries"], body["reply_pub"]), desk["customer"])
    made = desk["client"].post("/sign-statement", json=body)
    assert made.status_code == 422 and made.json()["detail"].startswith("no statement")


def _unnamed(rows):
    """The last decision row with its kind dropped and the chain re-sealed.
    Read with no kind, the row hashes as a base row, whose hash does not
    cover the decision columns, yet a reader that defaults the kind would
    take its entry as a decision."""
    rows = copy.deepcopy(rows)
    del rows[-1]["record_kind"]
    return _seal(rows)


def test_a_decision_on_a_row_that_names_no_kind_is_not_signed(desk):
    rows = _unnamed(desk["record"].rows)
    assert tc.recompute_current_hash(rows[-1]) == rows[-1]["current_hash"]
    made = desk["client"].post("/sign-statement", json=_request(
        desk, rows=rows, decision=rows[-1]["current_hash"]))
    assert made.status_code == 422
    assert [e["granted"] for e in _log(desk) if e["event"] == "sign_statement"] == [False]


def _logged_refusal(desk, made, status):
    """Step 35: a malformed request gets a refusal with a record, and the log
    still serves and verifies afterwards."""
    assert made.status_code == status, made.text
    log = desk["client"].get("/audit-log")
    assert log.status_code == 200
    [event] = [e for e in log.json()["events"] if e["event"] == "sign_statement"]
    assert event["granted"] is False
    assert verify_audit_log(log.json()["events"], log.json()["log_sign_pub"])["ok"] is True


@pytest.mark.parametrize("auth_sig", [123, None, "abc", "été", ["x"]])
def test_a_malformed_signature_is_a_logged_refusal(desk, auth_sig):
    body = dict(_request(desk), auth_sig=auth_sig)
    _logged_refusal(desk, desk["client"].post("/sign-statement", json=body), 403)


def test_a_replica_id_that_is_not_text_is_a_logged_refusal(desk):
    made = desk["client"].post("/sign-statement", json={"replica_id": [REPLICA]})
    _logged_refusal(desk, made, 403)


def test_a_body_that_is_not_an_object_is_a_logged_refusal(desk):
    made = desk["client"].post("/sign-statement", json=[{"replica_id": REPLICA}])
    assert made.status_code == 422
    events = desk["client"].get("/audit-log").json()["events"]
    assert [e["granted"] for e in events if e["event"] == "sign_statement"] == [False]


def test_a_refusal_carrying_nan_leaves_the_log_readable(desk):
    raw = '{"replica_id": "%s", "requester": "x", "decision_hash": NaN}' % REPLICA
    made = desk["client"].post("/sign-statement", content=raw,
                               headers={"content-type": "application/json"})
    _logged_refusal(desk, made, 403)


@pytest.mark.parametrize("spoil", [
    lambda entries: entries[0].update(envelope="not-an-envelope"),
    lambda entries: entries.append("not-an-entry"),
])
def test_an_entry_that_cannot_be_read_is_a_logged_refusal_not_a_crash(desk, spoil):
    body = _request(desk)
    spoil(body["entries"])
    body["auth_sig"] = tc.sign(statement_authorization(
        REPLICA, REQUESTER, body["nonce"], body["decision_hash"], body["lens"],
        body["entries"], body["reply_pub"]), desk["customer"])
    _logged_refusal(desk, desk["client"].post("/sign-statement", json=body), 422)


def test_a_plaintext_that_is_not_a_row_is_a_logged_refusal(desk):
    rows = desk["record"].rows
    body = _request(desk)
    last = rows[-1]
    body["entries"][-1]["envelope"] = tc.seal(b"[1, 2]", desk["recipient"], {
        "replica_id": REPLICA, "primary_id": last["id"], "current_hash": last["current_hash"]})
    body["auth_sig"] = tc.sign(statement_authorization(
        REPLICA, REQUESTER, body["nonce"], body["decision_hash"], body["lens"],
        body["entries"], body["reply_pub"]), desk["customer"])
    _logged_refusal(desk, desk["client"].post("/sign-statement", json=body), 422)


def test_a_captured_request_gives_its_submitter_nothing_readable(desk):
    """Step 36: the statement comes back sealed to the reply key the customer
    signed over, so whoever submits a captured request cannot read it, and
    cannot swap in a reply key of their own."""
    body = _request(desk)
    made = desk["client"].post("/sign-statement", json=copy.deepcopy(body))
    assert made.status_code == 200
    assert "footing" not in made.text and "statement" not in made.json()
    with pytest.raises(tc.CustodyError):
        tc.open_envelope(made.json()["sealed_statement"], tc.generate_recipient_keypair()[0],
                         statement_reply_aad(REPLICA, body["decision_hash"], body["nonce"]))
    assert _opened(desk, made, body)["footing"]["status"] == bp.STATUS_BREAK_UNEXPLAINED
    redirected = dict(_request(desk, nonce="n-2"), reply_pub=tc.generate_recipient_keypair()[1])
    refused = desk["client"].post("/sign-statement", json=redirected)
    assert refused.status_code == 403 and "signature invalid" in refused.json()["detail"]


def test_a_refusal_does_not_put_row_content_in_the_public_log(desk):
    """Step 36: a refusal raised from the rows' own content is logged and
    returned by its kind only. The custodian's own checks keep their words."""
    record = Record()
    record.decide(MIDDLE, "approve")
    record.decide({"score": 25}, "deny")                  # debt missing: not comparable
    cause = record.entry(record.rows, -1)["not_comparable_because"]
    desk["record"] = record
    made = desk["client"].post("/sign-statement", json=_request(desk))
    assert made.status_code == 422
    public = desk["client"].get("/audit-log").text
    assert cause not in public and cause not in made.text
    assert "StatementError" in made.json()["detail"]


def _older_home(tmp_path):
    home = tmp_path / "older"
    first = CustodianState(str(home))
    older = {k: v for k, v in first.keys.items() if not k.startswith("statement_")}
    with open(first.keys_path, "w") as fh:
        json.dump(older, fh)
    return home, first.keys_path, older


def test_a_loose_keys_file_is_owner_only_once_it_holds_the_statement_key(tmp_path):
    """Step 37: a keys.json restored without its mode is replaced by an
    owner-only file before the statement key is written into it."""
    home, path, _ = _older_home(tmp_path)
    os.chmod(path, 0o644)
    assert CustodianState(str(home)).keys["statement_sign_priv"]
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


def test_a_failed_key_write_leaves_the_keys_already_there(tmp_path, monkeypatch):
    """Step 37: the recipient key, the only key that opens the replica,
    survives a write that fails partway, and no temporary file is left."""
    home, path, older = _older_home(tmp_path)

    def disk_full(*args, **kwargs):
        raise OSError(28, "No space left on device")
    with monkeypatch.context() as m:
        m.setattr(json, "dump", disk_full)
        with pytest.raises(OSError):
            CustodianState(str(home))
    with open(path) as fh:
        assert json.load(fh) == older
    assert sorted(os.listdir(home)) == ["keys.json"]
