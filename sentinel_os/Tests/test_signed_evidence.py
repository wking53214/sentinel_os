"""
test_signed_evidence -- contract and disclosure rows are signed over their content.

A retention, egress or disclosure conclusion is read from these rows. Their writers could leave
the name out, and a row with no name had no signature to miss: somebody holding only the
restricted database login added one false contract_deletion row, both checkers accepted the
chain, and an overdue finding became "deleted on time".

The attacker here is that login (_forge connects as the runtime account), unless a test says
they also hold a key.

Requires a live Postgres (PG_CONFIG in Tests/conftest.py) whose user may create databases.
"""

import json
import logging
import os
from datetime import datetime, timedelta, timezone

import psycopg2
import pytest

import twin_custody as tc
from Tests.conftest import PG_CONFIG, before_the_link_check
from Tests.test_anchor_guard import _KEY, world  # noqa: F401  (fixture)
from Tests.test_contract_attestation import _contract, _seed_two_counterparties
from Tests.test_contract_retention import _contract as _retention_contract
from Tests.test_signed_decisions import _rows, verify_receipts
from canonical_fields import EVIDENCE_ATTESTATION_RECORD_KIND, SIGNED_EVIDENCE_KINDS
from contract_cassette import ContractCassetteRegistry
from contract_egress import EgressRequest, request_egress
from contract_retention import sweep
from governance import authorized_by_attestation as att
from governance.ledger_postgres import EVIDENCE_SERVICE
from witness_checks import check_rows

KEY, OTHER = _KEY.encode(), b"a-key-this-ledger-does-not-list"
NOW = datetime.now(timezone.utc)
WHO = "acme-bank"


def _ago(days):
    return (NOW - timedelta(days=days)).isoformat()


DELETION = {"counterparty": WHO, "ingest_id": "ING-1", "deleted_at": _ago(150), "scope": "active",
            "method": "hard delete", "stamp": "attested"}


def _approval(state="granted", approval_id="AP-1", **more):
    return {"counterparty": WHO, "approval_id": approval_id, "state": state, "recipient": "vendor-x",
            "recipient_class": "subcontractor", "scope": "customer_records", "granted_at": _ago(30),
            "expires_at": "", "revoked_at": _ago(20) if state == "revoked" else "", **more}


def _grant(ledger, state="granted", approval_id="AP-1"):
    body = _approval(state, approval_id)
    ledger.record_contract_approval(contract_version="c:1", approver="compliance", **body)


def _forge(world, kind, data, key=None, form="abv3", name=None, **columns):  # noqa: F811
    """One row with a correct link and plain hash, added with the restricted login alone.
    With `key`, signed by it as well, in the form given."""
    open_ledger, run, _ = world
    row = {**dict.fromkeys(tc.SHIPPED_COLUMNS), "record_kind": kind, "action_type": kind,
           "node": "n", "reason": "forged", "cassette_version": "c:1", "data": data,
           "authorized_by": name, **columns, "previous_hash": _rows(run)[-1]["current_hash"]}
    if key:
        row["authorized_by"] = name or "compliance"
        row["authorized_by_sig"] = att.sign_authorized_by(
            row["authorized_by"], row["previous_hash"], kind, key,
            tc.content_prehash_of(row) if form == "abv3" else None)
    row["current_hash"] = tc.recompute_current_hash(row)
    return _insert_as_the_writer(open_ledger.dbname, row)


def _insert_as_the_writer(dbname, row):
    cols = [c for c in tc.SHIPPED_COLUMNS if c not in ("id", "timestamp")]
    conn = psycopg2.connect(**{**PG_CONFIG, "dbname": dbname,
                               "user": os.environ["ICEBERG_LEDGER_RUNTIME_USER"],
                               "password": os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"]})
    try:
        cur = conn.cursor()
        cur.execute(f"INSERT INTO ledger_entries ({', '.join(cols)}) "
                    f"VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id",
                    [json.dumps(row[c]) if isinstance(row[c], (dict, list)) else row[c] for c in cols])
        conn.commit()
        return cur.fetchone()[0]
    finally:
        conn.close()


def _first_failure(world, ledger, keys=KEY):  # noqa: F811
    """The id both checkers and the offline tool name first. They must agree."""
    _, run, anchor = world
    rows = _rows(run)
    primary = ledger.verify_chain(mode="audit")["violations"]
    witness = tc.verify_rows(rows, keys)
    offline = verify_receipts.verify(rows, tc.read_head_anchor(str(anchor)), att.KeySet(KEY))
    if not primary:
        assert witness is None and offline[0] not in (tc.VIOLATION_UNATTESTED, tc.VIOLATION_TAMPERED)
        return None
    first = int(primary[0].split(":")[0].split()[1])
    assert witness[0] == offline[1] == first, (primary, witness, offline)
    return first


def _retention(ledger):
    [finding] = sweep(ledger, _retention_contract(max_days=90), now=NOW)
    return finding.status


def _may_leave(ledger, approval_id="AP-1"):
    registry = ContractCassetteRegistry()
    registry.register(_contract(WHO))
    return request_egress(ledger, registry, EgressRequest(
        counterparty_id=WHO, data_scope="customer_records", recipient="vendor-x",
        recipient_class="subcontractor", purpose="fraud_screening",
        approval_reference=approval_id, occurred_at=NOW.isoformat())).decision == "authorized"


# --- what is written ----------------------------------------------------------

def test_every_contract_and_disclosure_row_is_named_and_signed_over_its_content(world):  # noqa: F811
    open_ledger, run, _ = world
    ledger = open_ledger()
    open_ledger()
    _seed_two_counterparties(ledger)
    ledger.record_regulatory_disclosure("lens:1", "Reg X", "check", "flag", "S-1", {"n": 1})
    rows = _rows(run)
    assert [r["record_kind"] for r in rows[:2]] == ["attestation_policy", EVIDENCE_ATTESTATION_RECORD_KIND]
    assert sum(r["record_kind"] == EVIDENCE_ATTESTATION_RECORD_KIND for r in rows) == 1
    evidence = [r for r in rows if r["record_kind"] in SIGNED_EVIDENCE_KINDS]
    assert {r["record_kind"] for r in evidence} == set(SIGNED_EVIDENCE_KINDS)
    for row in evidence:
        assert row["authorized_by_sig"].startswith("abv3.")
        assert tc.verify_row_attestation(row, KEY)[0] == att.STATUS_OK
        for field in row["data"]:
            if field not in ("record_kind", "parameter_changed"):
                edited = {**row, "data": {**row["data"], field: "edited"}}
                assert tc.verify_row_attestation(edited, KEY)[0] == att.STATUS_INVALID, field
    names = {r["record_kind"]: r["authorized_by"] for r in evidence}
    assert names["contract_deletion"] == EVIDENCE_SERVICE + "contract_deletion"
    assert names["regulatory_disclosure"] == EVIDENCE_SERVICE + "regulatory_disclosure"
    assert (names["contract_approval"], names["contract_egress"]) == ("compliance", "export-service")
    assert _first_failure(world, ledger) is None and tc.verify_rows(rows) is None


# --- what both checkers refuse ------------------------------------------------

@pytest.mark.parametrize("kind", SIGNED_EVIDENCE_KINDS)
@pytest.mark.parametrize("how, missing", [
    ({}, "no name and no signature"),
    ({"name": "compliance"}, "carries no signature"),
    ({"key": KEY, "form": "abv2"}, "no signature over its content"),  # an older worker's row
])
def test_a_row_not_signed_over_its_content_is_unattested_everywhere(world, kind, how, missing):  # noqa: F811
    open_ledger, run, _ = world
    ledger = open_ledger()
    forged = _forge(world, kind, DELETION, decision_output={"n": 1}, **how)
    assert _first_failure(world, ledger) == _first_failure(world, ledger, None) == forged
    [violation] = ledger.verify_chain(mode="audit")["violations"]
    assert "UNATTESTED" in violation and missing in violation
    assert missing in tc.verify_rows(_rows(run), KEY)[2]


def test_rows_from_before_the_marker_are_untouched(world, monkeypatch):  # noqa: F811
    """Unnamed, unsigned, and written before any of this: they verify and still count."""
    open_ledger, run, _ = world
    with monkeypatch.context() as before:
        before.delenv(tc.HEAD_ANCHOR_ENV)
        before.delenv(att.ENV_KEY)
        before.setenv(att.ENV_DEV_OVERRIDE, "1")
        old = open_ledger()
        old.record_contract_ingest("c:1", WHO, "ING-1", "records", _ago(200))
        old.record_contract_deletion("c:1", **{k: v for k, v in DELETION.items() if k != "stamp"})
    stored = _rows(run)
    assert [r["authorized_by"] for r in stored] == [None, None]
    monkeypatch.delenv(tc.HEAD_ANCHOR_ENV)
    ledger = open_ledger()
    assert _rows(run)[:2] == stored
    assert ledger.verify_chain()["ok"] and tc.verify_rows(_rows(run), KEY) is None
    assert _retention(ledger) == "deleted_on_time"


# --- what a conclusion is read from -------------------------------------------

@pytest.mark.parametrize("how", [
    {}, {"name": "ops"}, {"key": OTHER}, {"key": KEY, "form": "abv2"},
    {"name": "ops", "authorized_by_sig": f"abv3.{att.key_fingerprint(KEY)}.{'0' * 64}"},
])
def test_a_forged_deletion_no_longer_turns_overdue_into_deleted_on_time(world, caplog, how):  # noqa: F811
    ledger = world[0]()
    ledger.record_contract_ingest("c:1", WHO, "ING-1", "records", _ago(200), authorized_by="ops")
    assert _retention(ledger) == "overdue"
    forged = _forge(world, "contract_deletion", DELETION, **how)
    with caplog.at_level(logging.ERROR):
        assert _retention(ledger) == "overdue"
    assert f"SECURITY: contract_deletion row {forged} is not counted" in caplog.text
    assert _first_failure(world, ledger) == forged
    ledger.record_contract_deletion("c:1", WHO, "ING-1", _ago(150), "active", "hard delete")
    assert _retention(ledger) == "deleted_on_time"  # the real one still counts


def test_a_deletion_signed_for_other_content_does_not_count(world):  # noqa: F811
    open_ledger, run, _ = world
    ledger = open_ledger()
    for ingest_id in ("ING-1", "ING-2"):
        ledger.record_contract_ingest("c:1", WHO, ingest_id, "records", _ago(200))
    ledger.record_contract_deletion("c:1", WHO, "ING-2", _ago(150), "active", "hard delete")
    real = _rows(run)[-1]
    moved = {**real, "data": {**real["data"], "ingest_id": "ING-1"}}
    moved["current_hash"] = tc.recompute_current_hash(moved)
    with before_the_link_check(run):
        _insert_as_the_writer(open_ledger.dbname, moved)
    findings = sweep(ledger, _retention_contract(max_days=90), now=NOW)
    assert {f.ingest_id: f.status for f in findings} == {"ING-1": "overdue", "ING-2": "deleted_on_time"}


def test_a_forged_approval_lets_nothing_leave(world):  # noqa: F811
    ledger = world[0]()
    for how in ({}, {"name": "compliance"}, {"key": OTHER}):
        _forge(world, "contract_approval", _approval(), **how)
        assert not _may_leave(ledger)
    _grant(ledger, approval_id="AP-2")
    assert _may_leave(ledger, "AP-2")


def test_copying_a_real_grant_does_not_undo_its_revocation(world):  # noqa: F811
    open_ledger, run, _ = world
    ledger = open_ledger()
    _grant(ledger)
    granted = _rows(run)[-1]
    assert _may_leave(ledger)
    _grant(ledger, "revoked")
    assert not _may_leave(ledger)
    with before_the_link_check(run):
        with pytest.raises(psycopg2.errors.UniqueViolation):
            _insert_as_the_writer(open_ledger.dbname, granted)
        _insert_as_the_writer(open_ledger.dbname, {**granted, "current_hash": "f" * 64})  # a false hash
    assert not _may_leave(ledger)


@pytest.mark.parametrize("retire", [False, True])
def test_a_revocation_that_cannot_be_checked_still_holds(world, monkeypatch, retire):  # noqa: F811
    """Signed with a key since retired, or not listed here. It may be real, so nothing leaves on
    that approval, whatever dates the row gives; a new approval is unaffected."""
    if retire:
        monkeypatch.setenv(att.ENV_KEYS_RETIRED, OTHER.decode())
    ledger = world[0]()
    _grant(ledger)
    _grant(ledger, approval_id="AP-2")
    _forge(world, "contract_approval", _approval("revoked", revoked_at="2999-01-01T00:00:00+00:00",
                                                 expires_at="2999-01-01T00:00:00+00:00"), key=OTHER)
    assert not _may_leave(ledger)
    assert _may_leave(ledger, "AP-2")


def test_an_arrival_that_cannot_be_checked_still_has_to_be_deleted(world):  # noqa: F811
    ledger = world[0]()
    _forge(world, "contract_ingest", {"counterparty": WHO, "ingest_id": "ING-1", "data_scope": "records",
                                      "received_at": _ago(200)}, key=OTHER)
    assert _retention(ledger) == "overdue"


def test_an_arrival_that_cannot_be_checked_does_not_replace_one_that_can(world):  # noqa: F811
    """The report reads the last arrival of an id, so a false later one would restart its clock."""
    ledger = world[0]()
    ledger.record_contract_ingest("c:1", WHO, "ING-1", "records", _ago(200))
    later = {"counterparty": WHO, "ingest_id": "ING-1", "data_scope": "records", "received_at": _ago(1)}
    for _ in range(3):
        _forge(world, "contract_ingest", later, key=OTHER)
    assert _retention(ledger) == "overdue"
    assert len(ledger.get_contract_rows(WHO)) == 1


def test_the_limit_is_on_the_rows_that_can_be_checked(world):  # noqa: F811
    ledger = world[0]()
    for n in range(3):
        _forge(world, "contract_ingest", {"counterparty": WHO, "ingest_id": f"FALSE-{n}"}, key=OTHER)
    ledger.record_contract_ingest("c:1", WHO, "ING-1", "records", _ago(200))
    assert "ING-1" in [r["data"]["ingest_id"] for r in ledger.get_contract_rows(WHO, limit=1)]


@pytest.mark.parametrize("listed", [False, True])
def test_a_key_dropped_from_the_settings_does_not_bring_a_forged_row_back(world, monkeypatch, listed):  # noqa: F811
    """The new key writes its own marker. What the old one's marker refused stays refused."""
    ledger = world[0]()
    ledger.record_contract_ingest("c:1", WHO, "ING-1", "records", _ago(200))
    _forge(world, "contract_deletion", DELETION)
    _forge(world, "contract_ingest", {"counterparty": WHO, "ingest_id": "ING-1", "received_at": _ago(1)})
    monkeypatch.delenv(tc.HEAD_ANCHOR_ENV)
    monkeypatch.setenv(att.ENV_KEY, "the-key-after-the-change")
    if listed:
        monkeypatch.setenv(att.ENV_KEYS_PREVIOUS, KEY.decode())
    assert _retention(world[0]()) == "overdue"


@pytest.mark.parametrize("received_at", [
    "9999-12-31T00:00:00+00:00", "0001-01-01T00:00:00+14:00", "2999-01-01", "no date", None, 5])
def test_an_arrival_with_an_impossible_date_does_not_stop_the_report(world, received_at):  # noqa: F811
    ledger = world[0]()
    ledger.record_contract_ingest("c:1", WHO, "ING-1", "records", _ago(200))
    _forge(world, "contract_ingest", {"counterparty": WHO, "ingest_id": "FALSE", "received_at": received_at},
           key=OTHER)
    assert _retention(ledger) == "overdue"


def test_a_false_arrival_planted_early_does_not_win_when_the_key_is_dropped(world, monkeypatch):  # noqa: F811
    """Then neither row can be checked, and the earlier date is the one that hides nothing."""
    ledger = world[0]()
    _forge(world, "contract_ingest", {"counterparty": WHO, "ingest_id": "ING-1", "received_at": _ago(1)},
           key=OTHER)
    ledger.record_contract_ingest("c:1", WHO, "ING-1", "records", _ago(200))
    monkeypatch.delenv(tc.HEAD_ANCHOR_ENV)
    monkeypatch.setenv(att.ENV_KEY, "the-key-after-the-change")
    assert _retention(world[0]()) == "overdue"


@pytest.mark.parametrize("unreadable", [
    pytest.param("9" * 5000, id="long-number"), pytest.param("[" * 5000 + "]" * 5000, id="deep")])
@pytest.mark.parametrize("column", ["data", "input_data", "decision_output", "policy_parameters",
                                    "cassette_snapshot", "ai_cost"])
def test_json_python_cannot_read_is_a_finding_and_stops_nothing(world, column, unreadable):  # noqa: F811
    open_ledger, run, _ = world
    ledger = open_ledger()
    ledger.record_contract_ingest("c:1", WHO, "ING-1", "records", _ago(200))
    kinds = (*SIGNED_EVIDENCE_KINDS, EVIDENCE_ATTESTATION_RECORD_KIND, "governance_decision",
             "observed_event", "floor_policy", "human_selection", "anchor_reseal", None)
    conn = psycopg2.connect(**{**PG_CONFIG, "dbname": open_ledger.dbname,
                               "user": os.environ["ICEBERG_LEDGER_RUNTIME_USER"],
                               "password": os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"]})
    body = f'{{"counterparty": "{WHO}", "ingest_id": "ING-1", "n": {unreadable}}}'
    for n, kind in enumerate(kinds):
        conn.cursor().execute(
            f"INSERT INTO ledger_entries (action_type, node, record_kind, {column}, previous_hash, current_hash) "
            "VALUES ('x', 'n', %s, %s, %s, %s)",
            (kind, body, _rows(run)[-1]["current_hash"], f"{n:064d}"))
        conn.commit()
    conn.close()
    assert _retention(ledger) == "overdue"
    assert len(ledger.verify_chain(mode="audit")["violations"]) >= len(kinds)
    assert tc.verify_rows(_rows(run), KEY)[1] in (tc.VIOLATION_TAMPERED, tc.VIOLATION_UNATTESTED)
    check_rows(_rows(run))


NOT_ASCII = f"abv3.{att.key_fingerprint(KEY)}.\u00e9"


def test_a_signature_that_is_not_ascii_is_a_finding_and_stops_nothing(world):  # noqa: F811
    open_ledger, run, _ = world
    ledger = open_ledger()
    ledger.bind_cassette_version("c:0", "a" * 64)
    _grant(ledger)
    ledger.record_contract_ingest("c:1", WHO, "ING-1", "records", _ago(200))
    odd = {"name": "ops", "authorized_by_sig": NOT_ASCII}
    first = _forge(world, "contract_deletion", DELETION, **odd)
    _forge(world, "regulatory_disclosure",
           {"regulation": "Reg X", "check": "check", "action": "flag", "subject": "S-1"},
           cassette_version="lens:1", decision_output={"n": 1}, **odd)
    _forge(world, EVIDENCE_ATTESTATION_RECORD_KIND, {"required_from": "x"}, **odd)
    _forge(world, "binding_attestation", {"required_from": "x"}, **odd)
    _forge(world, "cassette_binding", {"cassette_version": "c:1"}, **odd)
    assert _retention(ledger) == "overdue" and _may_leave(ledger)
    assert ledger.record_regulatory_disclosure(
        "lens:1", "Reg X", "check", "flag", "S-1", {"n": 1})["status"] == "created"
    assert open_ledger().bind_cassette_version("c:1", "a" * 64)["status"] == "created"
    assert _first_failure(world, ledger) == first


@pytest.mark.parametrize("kind", [EVIDENCE_ATTESTATION_RECORD_KIND, "binding_attestation", "cassette_binding"])
def test_a_body_that_is_not_an_object_is_a_finding_and_stops_nothing(world, kind):  # noqa: F811
    open_ledger, run, _ = world
    ledger = open_ledger()
    ledger.bind_cassette_version("c:0", "a" * 64)
    last = _rows(run)[-1]
    row = {**dict.fromkeys(tc.SHIPPED_COLUMNS), "record_kind": kind, "action_type": kind, "node": "n",
           "reason": "forged", "cassette_version": "c:1", "data": [1], "authorized_by": "ops",
           "authorized_by_sig": NOT_ASCII, "previous_hash": last["current_hash"], "current_hash": "f" * 64}
    forged = _insert_as_the_writer(open_ledger.dbname, row)
    again = open_ledger()
    assert again.bind_cassette_version("c:1", "a" * 64)["status"] == "created"
    assert _first_failure(world, ledger) == forged


def test_a_row_placed_before_a_real_one_does_not_make_the_real_one_a_copy(world, monkeypatch):  # noqa: F811
    """A row number is taken before the row is committed, so a forger who waits can land in front
    of a real revocation and carry its signature. With an anchor the ledger stops instead."""
    monkeypatch.delenv(tc.HEAD_ANCHOR_ENV)
    open_ledger, run, _ = world
    ledger = open_ledger()
    _grant(ledger)
    _grant(ledger, "revoked")
    revoked = _rows(run)[-1]
    run("ALTER TABLE ledger_entries DISABLE TRIGGER USER")
    run("UPDATE ledger_entries SET id = id + 100 WHERE id = %s", revoked["id"])
    run("ALTER TABLE ledger_entries ENABLE TRIGGER USER")
    run("SELECT setval(pg_get_serial_sequence('ledger_entries', 'id'), %s)", revoked["id"] - 1)
    with before_the_link_check(run):
        early = _insert_as_the_writer(open_ledger.dbname, {
            **revoked, "data": {**revoked["data"], "state": "granted"}, "current_hash": "f" * 64})
    assert early < revoked["id"] + 100
    run("SELECT setval(pg_get_serial_sequence('ledger_entries', 'id'), %s)", revoked["id"] + 100)
    assert not _may_leave(ledger)
    assert [r["data"]["state"] for r in ledger.get_contract_rows(WHO)
            if r["record_kind"] == "contract_approval"] == ["granted", "revoked"]


def test_a_forged_row_of_an_odd_shape_does_not_stop_the_report(world):  # noqa: F811
    ledger = world[0]()
    ledger.record_contract_ingest("c:1", WHO, "ING-1", "records", _ago(200))
    for odd in ({"approval_id": ["x"]}, {"approval_id": {"a": 1}}, {"approval_id": None}):
        _forge(world, "contract_approval", _approval("revoked", **odd), key=OTHER)
    _forge(world, "contract_deletion", {"counterparty": WHO}, decision_output=[1])
    assert _retention(ledger) == "overdue"


def test_a_forged_disclosure_does_not_keep_the_real_one_off_the_chain(world):  # noqa: F811
    open_ledger, run, _ = world
    ledger = open_ledger()
    _forge(world, "regulatory_disclosure",
           {"regulation": "Reg X", "check": "check", "action": "flag", "subject": "S-1"},
           cassette_version="lens:1", decision_output={"n": 1})
    real = ("lens:1", "Reg X", "check", "flag", "S-1", {"n": 1})
    assert ledger.record_regulatory_disclosure(*real)["status"] == "created"
    assert ledger.record_regulatory_disclosure(*real)["status"] == "already_recorded"


# --- the marker ---------------------------------------------------------------

def test_a_marker_added_by_hand_does_not_stand_in_for_the_real_one(world, monkeypatch):  # noqa: F811
    """It would be the service saying when signing began. Only one a held key signed counts."""
    open_ledger, run, _ = world
    with monkeypatch.context() as before:
        before.delenv(tc.HEAD_ANCHOR_ENV)
        before.delenv(att.ENV_KEY)
        before.setenv(att.ENV_DEV_OVERRIDE, "1")
        open_ledger().append("threshold_adjust", "n", 0.1, 0.2, "r", {})
    _forge(world, EVIDENCE_ATTESTATION_RECORD_KIND, {"required_from": "2001-01-01"}, key=OTHER)
    monkeypatch.delenv(tc.HEAD_ANCHOR_ENV)
    open_ledger()
    markers = [r for r in _rows(run) if r["record_kind"] == EVIDENCE_ATTESTATION_RECORD_KIND]
    assert [tc.verify_row_attestation(m, KEY)[0] for m in markers] == [att.STATUS_UNKNOWN_KEY, att.STATUS_OK]


def test_somebody_who_holds_the_key_too_is_not_stopped(world):  # noqa: F811
    """The limit, asserted so that it cannot be forgotten: a compromised writer holds both the
    login and the key. Only a signer outside the writer changes this answer."""
    ledger = world[0]()
    ledger.record_contract_ingest("c:1", WHO, "ING-1", "records", _ago(200))
    _forge(world, "contract_deletion", DELETION, key=KEY)
    assert _retention(ledger) == "deleted_on_time"
    assert _first_failure(world, ledger) is None
