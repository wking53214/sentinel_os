"""The bar chain on the ledger: bar_commitment and bar_notice rows.

Real PostgreSQL. Each entry is hashed through the one shared fixed form, so
verify_chain and the twin recompute it with no per-kind code; the ledger
refuses an entry that is not the next one of its counterparty's chain; and
the rows never read as contract rows.
"""
import json
import threading
import time

import psycopg2
import pytest

import bar_proofs as bpf
import twin_custody as tc
from canonical_fields import (BAR_COMMITMENT_RECORD_KIND, BAR_NOTICE_RECORD_KIND,
                              CONTRACT_CANONICAL_FIELDS)
from governance.ledger_postgres import BAR_PINNED_KEYS_ENV
from Tests.conftest import PG_CONFIG as RAW_PG_CONFIG
from Tests.test_floor_policy import _chain, marked_ledger  # noqa: F401  (marked_ledger: fixture)

SIGNER_PRIV, SIGNER_PUB = bpf.generate_keypair()
WITNESS_PRIV, WITNESS_PUB = bpf.generate_keypair()
SIGNER = "bar-signer:test"
GRID = {"factors": ["a"], "sizes": [2], "cut_points": {"a": [10]},
        "directions": {"a": "higher"}, "on_cut": {"a": None}}
ROSTER = {"r1": bpf.generate_keypair()[1], "r2": bpf.generate_keypair()[1]}
PINNED = {cp: {"signer": SIGNER_PUB, "witness": WITNESS_PUB, "roster": ROSTER,
               "lens": f"binding_precedent:{cp}/p:1.0"} for cp in ("acme", "zenith")}


@pytest.fixture
def ledger(marked_ledger, monkeypatch):  # noqa: F811  (the imported fixture, wiped afterwards)
    monkeypatch.setenv(BAR_PINNED_KEYS_ENV, json.dumps(PINNED))
    return marked_ledger


def _seal(body, signer_priv=SIGNER_PRIV, witness_priv=WITNESS_PRIV):
    body["digest"] = bpf.entry_digest(body)
    body["signer_sig"] = bpf.sign(bpf.entry_body(body), signer_priv)
    if witness_priv:
        body["witness_sig"] = bpf.sign(bpf.witness_payload(body), witness_priv)
    return body


def _entry(counterparty, seq, prev, schema=bpf.COMMITMENT_SCHEMA):
    body = {"schema": schema, "seq": seq, "counterparty": counterparty, "grid": GRID,
            "prev_digest": prev}
    lens = f"binding_precedent:{counterparty}/p:1.0"
    if schema == bpf.COMMITMENT_SCHEMA:
        body.update(map_root=bpf.sha256_hex(b"root%d" % seq), lens_identity=lens,
                    roster=ROSTER, last_row_id=10 * seq)
    else:
        body.update(retracted_root=bpf.sha256_hex(b"r"), from_identity=lens,
                    to_identity=f"binding_precedent:{counterparty}/p:2.0", reason="tightening",
                    reviewer_sigs={})
    return _seal(body)


def _three(ledger, counterparty="acme"):
    first = _entry(counterparty, 0, bpf.GENESIS)
    notice = _entry(counterparty, 1, first["digest"], bpf.NOTICE_SCHEMA)
    second = _entry(counterparty, 2, notice["digest"])
    for e in (first, notice, second):
        ledger.record_bar_entry(e, authorized_by=SIGNER)
    return [first, notice, second]


def _bar_rows():
    return [r for r in _chain() if r["record_kind"] in (BAR_COMMITMENT_RECORD_KIND,
                                                        BAR_NOTICE_RECORD_KIND)]


def test_both_kinds_are_hashed_through_the_one_shared_list():
    for kind in (BAR_COMMITMENT_RECORD_KIND, BAR_NOTICE_RECORD_KIND):
        assert CONTRACT_CANONICAL_FIELDS[kind] == ("bar_counterparty", "seq", "entry")


def test_entries_are_recorded_verified_and_recomputed_by_the_twin(ledger):
    written = _three(ledger)
    assert ledger.bar_chain("acme") == written
    assert ledger.verify_chain()["ok"] is True
    rows = _bar_rows()
    assert [r["record_kind"] for r in rows] == ["bar_commitment", "bar_notice", "bar_commitment"]
    assert all(r["authorized_by"] == SIGNER for r in rows)
    for row in rows:
        assert tc.recompute_current_hash(row) == row["current_hash"]


@pytest.mark.parametrize("bad", ["skipped_seq", "wrong_prev", "repeat", "dishonest_digest",
                                 "not_an_entry", "no_signer"])
def test_an_entry_that_is_not_the_next_one_is_refused_and_nothing_is_written(ledger, bad):
    first = _entry("acme", 0, bpf.GENESIS)
    ledger.record_bar_entry(first, authorized_by=SIGNER)
    entry = {"skipped_seq": _entry("acme", 2, first["digest"]),
             "wrong_prev": _entry("acme", 1, bpf.sha256_hex(b"elsewhere")),
             "repeat": first,
             "dishonest_digest": dict(_entry("acme", 1, first["digest"]), map_root="x"),
             "not_an_entry": {"schema": "other", "seq": 1},
             "no_signer": _entry("acme", 1, first["digest"])}[bad]
    with pytest.raises(ValueError):
        ledger.record_bar_entry(entry, authorized_by="" if bad == "no_signer" else SIGNER)
    assert len(ledger.bar_chain("acme")) == 1


def test_two_writers_racing_for_one_position_cannot_both_win(ledger):
    """RT-12: the next-entry check runs under the append lock. A third
    connection holds that lock until both writers are queued on it; a check
    made before the lock would let both rivals through."""
    from governance.ledger_postgres import PostgreSQLLedger
    first = _entry("acme", 0, bpf.GENESIS)
    ledger.record_bar_entry(first, authorized_by=SIGNER)
    rivals = [_seal(dict(_entry("acme", 1, first["digest"]), map_root=bpf.sha256_hex(b"rival%d" % n)))
              for n in (2, 3)]
    writers = [PostgreSQLLedger(**RAW_PG_CONFIG) for _ in rivals]
    outcomes = []
    holder = psycopg2.connect(connect_timeout=2, **RAW_PG_CONFIG)
    holder.autocommit = True
    try:
        holder.cursor().execute("SELECT pg_advisory_lock(hashtext('ledger_entries'))")

        def write(writer, rival):
            try:
                writer.record_bar_entry(rival, authorized_by=SIGNER)
                outcomes.append("recorded")
            except ValueError:
                outcomes.append("refused")
        threads = [threading.Thread(target=write, args=pair) for pair in zip(writers, rivals)]
        for thread in threads:
            thread.start()
        watch = holder.cursor()
        for _ in range(200):
            watch.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
            if watch.fetchone()[0] >= len(rivals):
                break
            time.sleep(0.05)
        holder.cursor().execute("SELECT pg_advisory_unlock(hashtext('ledger_entries'))")
        for thread in threads:
            thread.join(timeout=30)
    finally:
        holder.close()
        for writer in writers:
            writer.close()
    assert sorted(outcomes) == ["recorded", "refused"]
    assert [e["seq"] for e in ledger.bar_chain("acme")] == [0, 1]


@pytest.mark.parametrize("pinned", [None, "not json", {}, {"acme": {"signer": SIGNER_PUB}},
                                    {"zenith": {"signer": SIGNER_PUB, "witness": WITNESS_PUB}}])
def test_no_entry_is_recorded_without_keys_pinned_for_its_counterparty(ledger, monkeypatch, pinned):
    """RT-13: the ledger checks entries under keys from its own configuration
    and has no default."""
    if pinned is None:
        monkeypatch.delenv(BAR_PINNED_KEYS_ENV)
    else:
        monkeypatch.setenv(BAR_PINNED_KEYS_ENV, pinned if isinstance(pinned, str) else json.dumps(pinned))
    with pytest.raises(ValueError, match=BAR_PINNED_KEYS_ENV):
        ledger.record_bar_entry(_entry("acme", 0, bpf.GENESIS), authorized_by=SIGNER)
    assert ledger.bar_chain("acme") == []


@pytest.mark.parametrize("forgery,finding", [
    ("other_signer", "BAD_SIGNATURE"), ("no_twin", "NOT_WITNESSED"),
    ("other_twin", "NOT_WITNESSED"), ("no_roster", "BAD_ROSTER"), ("bad_grid", "BAD_GRID")])
def test_the_ledger_refuses_an_entry_its_pinned_keys_do_not_vouch_for(ledger, forgery, finding):
    """RT-13: an operator who can call record_bar_entry cannot write a chain
    the signer and twin never signed, nor one a person would find broken."""
    body = {k: v for k, v in _entry("acme", 0, bpf.GENESIS).items() if k not in bpf.UNSIGNED_FIELDS}
    if forgery == "other_signer":
        entry = _seal(body, signer_priv=bpf.generate_keypair()[0])
    elif forgery == "no_twin":
        entry = _seal(body, witness_priv=None)
    elif forgery == "other_twin":
        entry = _seal(body, witness_priv=bpf.generate_keypair()[0])
    elif forgery == "no_roster":
        entry = _seal(dict(body, roster={}))
    else:
        entry = _seal(dict(body, grid={"factors": ["a"], "sizes": [2]}))
    with pytest.raises(ValueError, match=finding):
        ledger.record_bar_entry(entry, authorized_by=SIGNER)
    assert ledger.bar_chain("acme") == []


def test_counterparties_keep_separate_chains(ledger):
    _three(ledger, "acme")
    _three(ledger, "zenith")
    assert [e["seq"] for e in ledger.bar_chain("zenith")] == [0, 1, 2]
    assert ledger.verify_chain()["ok"] is True


def test_bar_rows_never_read_as_contract_rows(ledger):
    _three(ledger)
    assert ledger.get_contract_rows("acme") == []


def test_an_edited_entry_breaks_verify_chain_and_the_twin(ledger):
    _three(ledger)
    conn = psycopg2.connect(connect_timeout=2, **RAW_PG_CONFIG)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("ALTER TABLE ledger_entries DISABLE TRIGGER USER;")
    cur.execute("""UPDATE ledger_entries
                   SET data = jsonb_set(data, '{entry,map_root}', '"forged"')
                   WHERE record_kind = 'bar_commitment' AND data->>'seq' = '0'""")
    cur.execute("ALTER TABLE ledger_entries ENABLE TRIGGER USER;")
    conn.close()
    with pytest.raises(Exception, match="verification failed"):
        ledger.verify_chain()
    row = _bar_rows()[0]
    assert tc.recompute_current_hash(row) != row["current_hash"]
