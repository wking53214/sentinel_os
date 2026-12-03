"""uai2_provider_execution ledger records: writer, both verifiers, twin custody.

Every test runs against its own freshly created database on a server named by
LEDGER_TEST_PG* environment variables. The test refuses to run against the
live ledger (database "iceberg" on localhost:5432) and skips when the
variables are absent. Run with --noconftest so the root conftest's setup,
which provisions roles on localhost:5432, is not loaded:

    LEDGER_TEST_ALLOW_DISPOSABLE=1 \
    LEDGER_TEST_PGHOST=127.0.0.1 LEDGER_TEST_PGPORT=55432 \
    LEDGER_TEST_PGUSER=ledgertest LEDGER_TEST_PGPASSWORD=... \
    LEDGER_TEST_PGDATABASE=ledgertest LEDGER_TEST_RUNTIME_PASSWORD=... \
    python3 -m pytest --noconftest Tests/test_uai2_provider_ledger.py
"""

import copy
import hashlib
import json
import os
import uuid
from datetime import datetime

import psycopg2
import pytest

from canonical_fields import (UAI2_PROVIDER_EXECUTION_RECORD_KIND,
                              uai2_provider_execution_canonical,
                              validate_uai2_provider_record)
from governance.ledger_postgres import PostgreSQLLedger, Uai2RecordRejected
import twin_custody
from twin_custody import (SHIPPED_COLUMNS, deep_verify_row,
                          generate_recipient_keypair, open_envelope,
                          recompute_current_hash, seal, verify_rows)
from twin_shipper import _row_plaintext


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


#: The live ledger's server port and database name. Both are refused no
#: matter which host string or loopback alias is used, because the port and
#: database name identify the live target, not the hostname spelling.
LIVE_LEDGER_PORT = 5432
LIVE_LEDGER_DBNAME = "iceberg"

#: The only database endpoint these tests may use: the uai2-ledger-test
#: container, published by Docker as 127.0.0.1:55432 -> container port 5432.
DISPOSABLE_HOST = "127.0.0.1"
DISPOSABLE_PORT = 55432
DISPOSABLE_DBNAME = "ledgertest"


def _config():
    env = os.environ
    if env.get("LEDGER_TEST_ALLOW_DISPOSABLE") != "1":
        pytest.skip("set LEDGER_TEST_ALLOW_DISPOSABLE=1 to run against a disposable test server")
    if not env.get("LEDGER_TEST_PGHOST") or not env.get("LEDGER_TEST_PGUSER"):
        pytest.skip("LEDGER_TEST_PG* not set; uai2 ledger tests need a disposable server")
    cfg = dict(host=env["LEDGER_TEST_PGHOST"],
               port=int(env.get("LEDGER_TEST_PGPORT", str(LIVE_LEDGER_PORT))),
               user=env["LEDGER_TEST_PGUSER"],
               password=env.get("LEDGER_TEST_PGPASSWORD", ""),
               maintenance=env.get("LEDGER_TEST_PGDATABASE", "postgres"),
               runtime_password=env.get("LEDGER_TEST_RUNTIME_PASSWORD"))
    if cfg["port"] == LIVE_LEDGER_PORT:
        pytest.fail("refusing: port 5432 is the live ledger server, on any host or loopback alias")
    if cfg["maintenance"] == LIVE_LEDGER_DBNAME:
        pytest.fail("refusing: the live ledger database must not be the maintenance database")
    if cfg["host"] != DISPOSABLE_HOST:
        pytest.fail(f"refusing: LEDGER_TEST_PGHOST must be exactly {DISPOSABLE_HOST!r} "
                    f"(the disposable test container), got {cfg['host']!r}")
    raw_port = env.get("LEDGER_TEST_PGPORT", str(LIVE_LEDGER_PORT))
    if raw_port != str(DISPOSABLE_PORT):
        pytest.fail(f"refusing: LEDGER_TEST_PGPORT must be exactly {DISPOSABLE_PORT} "
                    f"(the disposable test container), got {raw_port!r}")
    if cfg["maintenance"] != DISPOSABLE_DBNAME:
        pytest.fail(f"refusing: LEDGER_TEST_PGDATABASE must be exactly {DISPOSABLE_DBNAME!r} "
                    f"(the disposable test database), got {cfg['maintenance']!r}")
    if cfg["runtime_password"] is None:
        pytest.skip("LEDGER_TEST_RUNTIME_PASSWORD not set")
    return cfg


def _admin(cfg, dbname):
    conn = psycopg2.connect(host=cfg["host"], port=cfg["port"], dbname=dbname,
                            user=cfg["user"], password=cfg["password"],
                            connect_timeout=5)
    conn.autocommit = True
    return conn


def make_record(outcome="success", schema="uai2.provenance.v1", content="OK",
                execution_id=None):
    """A UAI-2-shaped record whose final.record_sha256 is computed the same
    way UAI-2 computes it: over the body with the digest field absent."""
    exec_id = execution_id or "stack-exec-" + uuid.uuid4().hex
    req_id = exec_id + ":request"
    inv_id = "stack-inv-" + uuid.uuid4().hex
    norm_id = exec_id + ":normalized-response"
    if outcome == "success":
        fields = {"content": content, "provider": "google-gemini",
                  "model": "gemini-test", "completion_status": "complete",
                  "usage": {"input_tokens": 13, "output_tokens": 9},
                  "request_id": "native-" + exec_id[-8:]}
        norm = {"stage_id": norm_id, "parent_id": inv_id, "state": "produced",
                "normalized_sha256": _digest(fields), "fields": fields}
        raw = {"state": "captured", "sha256": _digest("raw:" + exec_id)}
        error = None
        http_status = None
    else:
        norm = {"stage_id": norm_id, "parent_id": inv_id, "state": "not_produced",
                "normalized_sha256": None, "fields": None}
        raw = {"state": "unavailable", "sha256": None}
        error = "http_error"
        http_status = 400
    req = {"stage_id": req_id, "parent_id": None,
           "logical_request_sha256": _digest("request:" + exec_id),
           "prompt_text_stored": False}
    inv = {"stage_id": inv_id, "parent_id": req_id, "execution_id": exec_id,
           "evidence_state": "present", "provider": "google-gemini",
           "model_requested": "gemini-test", "native_request_id": None,
           "outcome": outcome, "error_category": error, "http_status": http_status,
           "latency_ms": 5, "wire_request_sha256": _digest("wire:" + exec_id),
           "raw_response": raw}
    final = {"stage_id": exec_id + ":final", "parent_id": exec_id,
             "child_ids": [req_id, inv_id, norm_id]}
    body = {"schema": schema, "execution_id": exec_id,
            "created_utc": "2026-11-06T21:00:00.000000Z", "outcome": outcome,
            "error_category": error,
            "environment": {"cns_package": "test", "cns_git_head": None,
                            "transport_trace_id": None},
            "stages": {"request": req, "adapter_invocation": inv,
                       "normalized_response": norm},
            "final": final}
    final["record_sha256"] = _digest(body)
    return body


@pytest.fixture
def ledger(monkeypatch):
    cfg = _config()
    monkeypatch.setenv("ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE", "1")
    name = "uai2test_" + uuid.uuid4().hex[:12]
    admin = _admin(cfg, cfg["maintenance"])
    admin.cursor().execute(f'CREATE DATABASE "{name}"')
    admin.close()
    ledger = PostgreSQLLedger(
        host=cfg["host"], port=cfg["port"], dbname=name, user=cfg["user"],
        password=cfg["password"], runtime_user="ledger_reader",
        runtime_password=cfg["runtime_password"])
    ledger.test_dbname = name
    ledger.test_cfg = cfg
    yield ledger
    ledger.pool.closeall()
    admin = _admin(cfg, cfg["maintenance"])
    admin.cursor().execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    admin.close()


def _owner(ledger):
    return _admin(ledger.test_cfg, ledger.test_dbname)


def _fetch_shipped(ledger, ledger_id):
    conn = _owner(ledger)
    cur = conn.cursor()
    cur.execute(f"SELECT {', '.join(SHIPPED_COLUMNS)} FROM ledger_entries WHERE id = %s",  # nosec B608 -- fixed column list
                (ledger_id,))
    row = dict(zip(SHIPPED_COLUMNS, cur.fetchone()))
    conn.close()
    return row


def _tamper(ledger, sql, params):
    """Simulate a database superuser editing a row: user triggers are disabled
    for the duration of one transaction, then re-enabled."""
    conn = _owner(ledger)
    cur = conn.cursor()
    cur.execute("ALTER TABLE ledger_entries DISABLE TRIGGER USER")
    cur.execute(sql, params)
    cur.execute("ALTER TABLE ledger_entries ENABLE TRIGGER USER")
    conn.commit()
    conn.close()


def _uai2_id(ledger, record):
    conn = _owner(ledger)
    cur = conn.cursor()
    cur.execute("SELECT id FROM ledger_entries WHERE record_kind = %s AND input_data->>'execution_id' = %s",
                (UAI2_PROVIDER_EXECUTION_RECORD_KIND, record["execution_id"]))
    ledger_id = cur.fetchone()[0]
    conn.close()
    return ledger_id


# --------------------------------------------------------------------------- #
# writer
# --------------------------------------------------------------------------- #
def test_valid_record_is_accepted_and_appended(ledger):
    record = make_record()
    result = ledger.record_uai2_provider_execution(record)
    assert result["status"] == "created"
    assert result["record_kind"] == UAI2_PROVIDER_EXECUTION_RECORD_KIND
    assert result["uai2_record_sha256"] == record["final"]["record_sha256"]
    assert result["current_hash"] and result["ledger_id"]
    assert ledger.verify_chain(mode="report")["violations"] == []


def test_original_uai2_record_digest_is_preserved_exactly(ledger):
    record = make_record()
    result = ledger.record_uai2_provider_execution(record)
    stored = _fetch_shipped(ledger, result["ledger_id"])["input_data"]
    assert stored == record
    assert stored["final"]["record_sha256"] == record["final"]["record_sha256"]


def test_sentinel_hash_binds_the_uai2_record(ledger):
    record = make_record()
    result = ledger.record_uai2_provider_execution(record)
    row = _fetch_shipped(ledger, result["ledger_id"])
    canonical = uai2_provider_execution_canonical(row["input_data"], row["reason"], row["previous_hash"])
    assert hashlib.sha256(json.dumps(canonical, sort_keys=True, default=str).encode()).hexdigest() == row["current_hash"]
    assert canonical["uai2_record_sha256"] == record["final"]["record_sha256"]
    assert row["current_hash"] != record["final"]["record_sha256"]


def test_failure_path_record_is_accepted(ledger):
    record = make_record(outcome="failure")
    result = ledger.record_uai2_provider_execution(record)
    assert result["status"] == "created"
    assert ledger.verify_chain(mode="report")["violations"] == []


# --------------------------------------------------------------------------- #
# verifiers
# --------------------------------------------------------------------------- #
def test_primary_verifier_accepts_untampered_record(ledger):
    ledger.record_uai2_provider_execution(make_record())
    report = ledger.verify_chain(mode="report")
    assert report["ok"] is True
    assert report["violations"] == []


def test_twin_verifier_accepts_untampered_record(ledger):
    result = ledger.record_uai2_provider_execution(make_record())
    row = _fetch_shipped(ledger, result["ledger_id"])
    assert recompute_current_hash(row) == row["current_hash"]
    ok, detail = deep_verify_row(row)
    assert ok, detail


def test_modified_embedded_content_is_rejected(ledger):
    result = ledger.record_uai2_provider_execution(make_record())
    _tamper(ledger, "UPDATE ledger_entries SET input_data = jsonb_set(input_data, '{stages,normalized_response,fields,content}', '\"FORGED\"') WHERE id = %s",
            (result["ledger_id"],))
    report = ledger.verify_chain(mode="report")
    assert report["violations"]
    ok, detail = deep_verify_row(_fetch_shipped(ledger, result["ledger_id"]))
    assert not ok


def test_modified_uai2_digest_is_rejected(ledger):
    result = ledger.record_uai2_provider_execution(make_record())
    _tamper(ledger, "UPDATE ledger_entries SET input_data = jsonb_set(input_data, '{final,record_sha256}', '\"" + "0" * 64 + "\"') WHERE id = %s",
            (result["ledger_id"],))
    report = ledger.verify_chain(mode="report")
    assert any("record_sha256" in v or "uai2 record invalid" in v for v in report["violations"])
    ok, _detail = deep_verify_row(_fetch_shipped(ledger, result["ledger_id"]))
    assert not ok


def test_modified_sentinel_payload_is_detected(ledger):
    result = ledger.record_uai2_provider_execution(make_record())
    _tamper(ledger, "UPDATE ledger_entries SET reason = 'uai2 execution forged' WHERE id = %s",
            (result["ledger_id"],))
    report = ledger.verify_chain(mode="report")
    assert any("hash" in v for v in report["violations"])
    ok, _detail = deep_verify_row(_fetch_shipped(ledger, result["ledger_id"]))
    assert not ok


def test_broken_previous_hash_linkage_is_detected(ledger):
    first = ledger.record_uai2_provider_execution(make_record())
    second = ledger.record_uai2_provider_execution(make_record())
    _tamper(ledger, "UPDATE ledger_entries SET previous_hash = 'not-the-head' WHERE id = %s",
            (second["ledger_id"],))
    assert any("chain broken" in v for v in ledger.verify_chain(mode="report")["violations"])
    assert first["ledger_id"] < second["ledger_id"]


# --------------------------------------------------------------------------- #
# rejection
# --------------------------------------------------------------------------- #
def test_unsupported_schema_is_rejected(ledger):
    with pytest.raises(Uai2RecordRejected):
        ledger.record_uai2_provider_execution(make_record(schema="uai2.provenance.v2"))


def test_invalid_digest_is_rejected_before_write(ledger):
    record = make_record()
    record["final"]["record_sha256"] = "f" * 64
    with pytest.raises(Uai2RecordRejected):
        ledger.record_uai2_provider_execution(record)
    assert _count(ledger) == 0


def test_duplicate_execution_id_is_refused_without_writing(ledger):
    record = make_record()
    ledger.record_uai2_provider_execution(record)
    with pytest.raises(Uai2RecordRejected, match="duplicate"):
        ledger.record_uai2_provider_execution(record)
    assert _count(ledger) == 1
    assert ledger.verify_chain(mode="report")["violations"] == []


def _count(ledger):
    conn = _owner(ledger)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM ledger_entries WHERE record_kind = %s",
                (UAI2_PROVIDER_EXECUTION_RECORD_KIND,))
    n = cur.fetchone()[0]
    conn.close()
    return n


# --------------------------------------------------------------------------- #
# existing record kinds keep their verification
# --------------------------------------------------------------------------- #
def test_existing_record_kinds_still_verify(ledger):
    ledger.append("legacy_check", "node-1", 1.0, 2.0, "legacy row", {"k": "v"})
    ledger.record_uai2_provider_execution(make_record())
    report = ledger.verify_chain(mode="report")
    assert report["violations"] == []
    conn = _owner(ledger)
    cur = conn.cursor()
    cur.execute("SELECT id FROM ledger_entries WHERE record_kind = 'legacy' OR action_type = 'legacy_check' ORDER BY id LIMIT 1")
    legacy_id = cur.fetchone()[0]
    conn.close()
    ok, detail = deep_verify_row(_fetch_shipped(ledger, legacy_id))
    assert ok, detail


# --------------------------------------------------------------------------- #
# twin custody: ship, receive, verify independently
# --------------------------------------------------------------------------- #
def test_record_ships_and_is_verified_by_the_twin(ledger):
    result = ledger.record_uai2_provider_execution(make_record())
    row = _fetch_shipped(ledger, result["ledger_id"])
    priv, pub = generate_recipient_keypair()
    aad = {"replica_id": "replica-test", "primary_id": int(row["id"]),
           "current_hash": row["current_hash"]}
    envelope = seal(_row_plaintext(row), pub, aad)
    received = json.loads(open_envelope(envelope, priv, aad))
    received["timestamp"] = str(row["timestamp"])
    assert received["input_data"] == row["input_data"]
    ok, detail = deep_verify_row(received)
    assert ok, detail


def test_twin_rejects_a_shipped_record_altered_in_transit(ledger):
    result = ledger.record_uai2_provider_execution(make_record())
    row = _fetch_shipped(ledger, result["ledger_id"])
    row["input_data"]["stages"]["normalized_response"]["fields"]["content"] = "FORGED"
    ok, _detail = deep_verify_row(row)
    assert not ok


# --------------------------------------------------------------------------- #
# validator: authoritative no-prompt checks (no database needed)
# --------------------------------------------------------------------------- #
def redigest(record):
    """Recompute final.record_sha256 as UAI-2 does, after a deliberate edit,
    so that only the check under test can fail."""
    body = dict(record)
    body["final"] = {k: v for k, v in record["final"].items() if k != "record_sha256"}
    record["final"]["record_sha256"] = _digest(body)
    return record


def test_incorrect_final_stage_id_is_rejected():
    record = make_record()
    record["final"]["stage_id"] = "stack-exec-wrong:final"
    errors = validate_uai2_provider_record(redigest(record))
    assert any("final stage id" in e for e in errors), errors
    assert not any("digest" in e for e in errors), errors


def test_invalid_evidence_state_is_rejected():
    record = make_record()
    record["stages"]["adapter_invocation"]["evidence_state"] = "maybe"
    errors = validate_uai2_provider_record(redigest(record))
    assert any("neither present nor unavailable" in e for e in errors), errors


def test_unavailable_evidence_with_success_outcome_is_rejected():
    record = make_record(outcome="failure")
    inv = record["stages"]["adapter_invocation"]
    inv["evidence_state"] = "unavailable"
    inv["outcome"] = "success"
    errors = validate_uai2_provider_record(redigest(record))
    assert any("must have invocation outcome unavailable" in e for e in errors), errors


def test_unavailable_evidence_claiming_a_captured_raw_response_is_rejected():
    record = make_record(outcome="failure")
    inv = record["stages"]["adapter_invocation"]
    inv["evidence_state"] = "unavailable"
    inv["outcome"] = "unavailable"
    inv["raw_response"] = {"state": "captured", "sha256": "a" * 64}
    errors = validate_uai2_provider_record(redigest(record))
    assert any("claims a captured raw response" in e for e in errors), errors


def test_present_evidence_with_unavailable_outcome_is_rejected():
    record = make_record()
    record["stages"]["adapter_invocation"]["outcome"] = "unavailable"
    errors = validate_uai2_provider_record(redigest(record))
    assert any("present evidence has invalid invocation outcome" in e for e in errors), errors


@pytest.mark.parametrize("stage", ["request", "adapter_invocation", "normalized_response"])
@pytest.mark.parametrize("bad", ["not-an-object", ["a", "list"], 7])
def test_malformed_nested_stage_is_reported_not_raised(stage, bad):
    record = make_record()
    record["stages"][stage] = bad
    errors = validate_uai2_provider_record(redigest(record))
    assert any(f"{stage} is not an object" in e for e in errors), errors


@pytest.mark.parametrize("bad", ["captured", ["x"]])
def test_malformed_raw_response_is_reported_not_raised(bad):
    record = make_record()
    record["stages"]["adapter_invocation"]["raw_response"] = bad
    errors = validate_uai2_provider_record(redigest(record))
    assert any("raw_response is not an object" in e for e in errors), errors


def test_valid_unavailable_evidence_record_passes():
    record = make_record(outcome="failure")
    record["error_category"] = "connection_error"
    inv = record["stages"]["adapter_invocation"]
    inv["evidence_state"] = "unavailable"
    inv["outcome"] = "unavailable"
    inv["error_category"] = "connection_error"
    inv["http_status"] = None
    inv["wire_request_sha256"] = None
    inv["raw_response"] = {"state": "unavailable", "sha256": None}
    assert validate_uai2_provider_record(redigest(record)) == []


# --------------------------------------------------------------------------- #
# config guard and digest recomputation (no database, no connection)
# --------------------------------------------------------------------------- #
def test_config_requires_explicit_disposable_opt_in(monkeypatch):
    monkeypatch.delenv("LEDGER_TEST_ALLOW_DISPOSABLE", raising=False)
    monkeypatch.setenv("LEDGER_TEST_PGHOST", "127.0.0.1")
    monkeypatch.setenv("LEDGER_TEST_PGUSER", "ledgertest")
    monkeypatch.setenv("LEDGER_TEST_PGPORT", "55432")
    monkeypatch.setenv("LEDGER_TEST_RUNTIME_PASSWORD", "x")
    with pytest.raises(pytest.skip.Exception):
        _config()


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "0.0.0.0"])
def test_config_refuses_the_live_port_on_any_loopback_alias(monkeypatch, host):
    monkeypatch.setenv("LEDGER_TEST_ALLOW_DISPOSABLE", "1")
    monkeypatch.setenv("LEDGER_TEST_PGHOST", host)
    monkeypatch.setenv("LEDGER_TEST_PGUSER", "ledgertest")
    monkeypatch.setenv("LEDGER_TEST_PGPORT", "5432")
    monkeypatch.setenv("LEDGER_TEST_RUNTIME_PASSWORD", "x")
    with pytest.raises(pytest.fail.Exception, match="live ledger server"):
        _config()


def test_config_refuses_the_live_database_name_as_maintenance_db(monkeypatch):
    monkeypatch.setenv("LEDGER_TEST_ALLOW_DISPOSABLE", "1")
    monkeypatch.setenv("LEDGER_TEST_PGHOST", "127.0.0.1")
    monkeypatch.setenv("LEDGER_TEST_PGUSER", "ledgertest")
    monkeypatch.setenv("LEDGER_TEST_PGPORT", "55432")
    monkeypatch.setenv("LEDGER_TEST_PGDATABASE", "iceberg")
    monkeypatch.setenv("LEDGER_TEST_RUNTIME_PASSWORD", "x")
    with pytest.raises(pytest.fail.Exception, match="maintenance database"):
        _config()


def _sentinel_hash(record, reason, previous_hash):
    canonical = uai2_provider_execution_canonical(record, reason, previous_hash)
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, default=str).encode()).hexdigest()


def test_recomputed_uai2_digest_does_not_rescue_a_stale_sentinel_hash():
    """Editing embedded UAI-2 content and recomputing the UAI-2 digest keeps
    the UAI-2 record internally valid, but the Sentinel current_hash stored for
    the original record no longer verifies: it binds the original digest."""
    original = make_record()
    reason = f"uai2 execution {original['execution_id']} outcome {original['outcome']}"
    stored_current_hash = _sentinel_hash(original, reason, "genesis")

    edited = copy.deepcopy(original)
    fields = edited["stages"]["normalized_response"]["fields"]
    fields["content"] = "FORGED"
    edited["stages"]["normalized_response"]["normalized_sha256"] = _digest(fields)
    redigest(edited)

    assert validate_uai2_provider_record(edited) == []
    assert edited["final"]["record_sha256"] != original["final"]["record_sha256"]
    assert _sentinel_hash(edited, reason, "genesis") != stored_current_hash


def _disposable_env(monkeypatch, **overrides):
    values = {"LEDGER_TEST_ALLOW_DISPOSABLE": "1", "LEDGER_TEST_PGHOST": "127.0.0.1",
              "LEDGER_TEST_PGUSER": "ledgertest", "LEDGER_TEST_PGPORT": "55432",
              "LEDGER_TEST_PGDATABASE": "ledgertest", "LEDGER_TEST_RUNTIME_PASSWORD": "x"}
    values.update(overrides)
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def test_config_accepts_only_the_disposable_endpoint(monkeypatch):
    _disposable_env(monkeypatch)
    cfg = _config()
    assert (cfg["host"], cfg["port"], cfg["maintenance"]) == ("127.0.0.1", 55432, "ledgertest")


@pytest.mark.parametrize("host", ["localhost", "0.0.0.0", "10.0.0.5", "127.0.0.2"])
def test_config_rejects_any_host_other_than_the_disposable_container(monkeypatch, host):
    _disposable_env(monkeypatch, LEDGER_TEST_PGHOST=host)
    with pytest.raises(pytest.fail.Exception, match="LEDGER_TEST_PGHOST must be exactly"):
        _config()


@pytest.mark.parametrize("port", ["55433", "5433", "55432 "])
def test_config_rejects_any_port_other_than_the_disposable_container(monkeypatch, port):
    _disposable_env(monkeypatch, LEDGER_TEST_PGPORT=port)
    with pytest.raises(pytest.fail.Exception, match="LEDGER_TEST_PGPORT must be exactly"):
        _config()


@pytest.mark.parametrize("database", ["postgres", "template1", "ledgertest2"])
def test_config_rejects_any_maintenance_database_other_than_ledgertest(monkeypatch, database):
    _disposable_env(monkeypatch, LEDGER_TEST_PGDATABASE=database)
    with pytest.raises(pytest.fail.Exception, match="LEDGER_TEST_PGDATABASE must be exactly"):
        _config()


def test_config_skips_when_runtime_password_variable_is_absent(monkeypatch):
    _disposable_env(monkeypatch)
    monkeypatch.delenv("LEDGER_TEST_RUNTIME_PASSWORD")
    with pytest.raises(pytest.skip.Exception, match="LEDGER_TEST_RUNTIME_PASSWORD not set"):
        _config()


def test_config_accepts_an_explicitly_empty_runtime_password(monkeypatch):
    _disposable_env(monkeypatch, LEDGER_TEST_RUNTIME_PASSWORD="")
    cfg = _config()
    assert cfg["runtime_password"] == ""


# --------------------------------------------------------------------------- #
# twin: malformed in-memory UAI-2 rows yield a controlled TAMPERED result
# --------------------------------------------------------------------------- #
def _twin_row(record, row_id=1, previous_hash="genesis"):
    """An in-memory row whose current_hash is the Sentinel canonical hash of
    the record as given. Nothing here touches a database."""
    reason = f"uai2 execution {record['execution_id']} outcome {record['outcome']}"
    canonical = uai2_provider_execution_canonical(record, reason, previous_hash)
    current = hashlib.sha256(json.dumps(canonical, sort_keys=True, default=str).encode()).hexdigest()
    return {"id": row_id, "record_kind": UAI2_PROVIDER_EXECUTION_RECORD_KIND,
            "input_data": record, "reason": reason, "previous_hash": previous_hash,
            "current_hash": current, "subject_digest": None, "shuffle_seed": None}


def test_twin_helper_builds_a_row_that_verifies():
    ok, detail = deep_verify_row(_twin_row(make_record()))
    assert ok, detail


def test_twin_reports_a_set_inside_uai2_input_data_as_tampered_not_raised():
    record = make_record()
    record["stages"]["adapter_invocation"]["wire_request_sha256"] = {"not", "json"}
    ok, detail = deep_verify_row(_twin_row(record))
    assert ok is False
    assert detail.startswith("TAMPERED") and "uai2 record malformed" in detail, detail
    assert "TypeError" in detail


def test_twin_reports_a_non_json_value_nested_in_uai2_input_data_as_tampered():
    record = make_record()
    record["stages"]["normalized_response"]["fields"]["created"] = datetime(2026, 11, 6)
    ok, detail = deep_verify_row(_twin_row(record))
    assert ok is False
    assert detail.startswith("TAMPERED") and "uai2 record malformed" in detail, detail


def test_twin_reports_a_circular_reference_in_uai2_input_data_as_tampered():
    circular = []
    circular.append(circular)
    record = make_record()
    record["stages"]["adapter_invocation"]["wire_request_sha256"] = circular
    ok, detail = deep_verify_row(_twin_row(record))
    assert ok is False
    assert detail.startswith("TAMPERED") and "ValueError" in detail, detail


def test_twin_reports_an_invalid_nested_stage_as_tampered_through_the_validator():
    record = make_record()
    record["stages"] = "not-an-object"
    ok, detail = deep_verify_row(_twin_row(record))
    assert ok is False
    assert detail.startswith("TAMPERED") and "uai2 record invalid" in detail, detail


def test_recompute_value_error_is_a_controlled_failure(monkeypatch):
    def raises_value_error(row):
        raise ValueError("synthetic recomputation failure")
    monkeypatch.setattr(twin_custody, "recompute_current_hash", raises_value_error)
    ok, detail = deep_verify_row(_twin_row(make_record()))
    assert ok is False
    assert detail.startswith("recompute-failed:ValueError"), detail


def test_verify_rows_reports_a_malformed_uai2_row_without_raising():
    malformed = make_record()
    malformed["stages"]["adapter_invocation"]["wire_request_sha256"] = {"not", "json"}
    bad = _twin_row(malformed, row_id=7)
    result = verify_rows([bad])
    assert result is not None
    row_id, kind, detail = result
    assert row_id == 7
    assert kind == "TAMPERED"
    assert "uai2 record malformed" in detail


def test_verify_rows_after_a_malformed_row_the_valid_row_still_verifies_on_its_own():
    malformed = make_record()
    malformed["stages"]["adapter_invocation"]["wire_request_sha256"] = {"not", "json"}
    bad = _twin_row(malformed, row_id=7)
    good = _twin_row(make_record(), row_id=8, previous_hash=bad["current_hash"])
    assert verify_rows([bad])[1] == "TAMPERED"
    assert deep_verify_row(good) == (True, None)


def test_verify_rows_still_accepts_a_clean_uai2_chain():
    first = _twin_row(make_record(), row_id=1)
    second = _twin_row(make_record(), row_id=2, previous_hash=first["current_hash"])
    assert verify_rows([first, second]) is None
