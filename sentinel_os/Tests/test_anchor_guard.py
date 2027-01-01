"""
test_anchor_guard -- the writer compares the head anchor with the chain before it seals again.

Before, every append re-stamped the anchor from whatever the table held, so a rewritten or
shortened chain was sealed as the new truth by the next ordinary row. Now a disagreement
leaves the file as it is, raises LedgerAnchorError and ends the worker; a named person can
accept the chain as it stands, and that is a row.

Requires a live Postgres (PG_CONFIG in Tests/conftest.py) whose user may create databases.
Every case gets a database and an anchor file of its own.
"""

import json
import os
import subprocess
import sys
import threading
import uuid
from types import SimpleNamespace

import psycopg2
import pytest

import twin_custody as tc
from Tests.conftest import PG_CONFIG
from governance import authorized_by_attestation as att
from governance.ledger_postgres import LedgerAnchorError, PostgreSQLLedger

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_KEY = "anchor-guard-test-key"


def _connect(dbname=PG_CONFIG["dbname"]):
    conn = psycopg2.connect(connect_timeout=2, **{**PG_CONFIG, "dbname": dbname})
    conn.autocommit = True
    return conn


@pytest.fixture
def world(tmp_path, monkeypatch):
    """(open a ledger, run as the owner, the anchor's path) on an empty database."""
    for var in (att.ENV_KEY_FILE, att.ENV_DEV_OVERRIDE, att.ENV_REQUIRE):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv(att.ENV_KEY, _KEY)
    anchor = tmp_path / "ledger.anchor"
    monkeypatch.setenv(tc.HEAD_ANCHOR_ENV, str(anchor))
    name = f"anchor_{uuid.uuid4().hex[:8]}"
    admin = _connect()
    admin.cursor().execute(f'CREATE DATABASE "{name}"')
    owner = _connect(name)
    opened = []

    def open_ledger(**over):
        opened.append(PostgreSQLLedger(**{**PG_CONFIG, "dbname": name}, **over))
        return opened[-1]

    def run(sql, *args):
        cur = owner.cursor()
        cur.execute(sql, args)
        return cur.fetchall() if cur.description else None

    open_ledger.dbname = name
    try:
        yield open_ledger, run, anchor
    finally:
        for ledger in opened:
            if not ledger.pool.closed:
                ledger.close()
        owner.close()
        admin.cursor().execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def _row(ledger, why="r"):
    return ledger.append("threshold_adjust", "n", 0.1, 0.2, why, {})


def _rewrite_first_plain_row(run):
    """As the table's owner: change an old row and recompute the chain after it."""
    run("ALTER TABLE ledger_entries DISABLE TRIGGER USER")
    prev = None
    rows = run(f"SELECT {', '.join(tc.SHIPPED_COLUMNS)} FROM ledger_entries ORDER BY id")
    for values in rows:
        row = dict(zip(tc.SHIPPED_COLUMNS, values))
        if row["reason"] == "row 0":
            row["reason"] = "rewritten"
        if prev is not None:
            row["previous_hash"] = prev
        prev = row["current_hash"] = tc.recompute_current_hash(row)
        run("UPDATE ledger_entries SET reason=%s, previous_hash=%s, current_hash=%s WHERE id=%s",
            row["reason"], row["previous_hash"], row["current_hash"], row["id"])
    run("ALTER TABLE ledger_entries ENABLE TRIGGER USER")


def _drop_last(run, n):
    run("ALTER TABLE ledger_entries DISABLE TRIGGER USER")
    run("DELETE FROM ledger_entries WHERE id IN "
        "(SELECT id FROM ledger_entries ORDER BY id DESC LIMIT %s)", n)
    run("ALTER TABLE ledger_entries ENABLE TRIGGER USER")


def _started(open_ledger, rows=3):
    ledger = open_ledger()
    for i in range(rows):
        assert _row(ledger, f"row {i}")
    return ledger


def test_a_rewritten_chain_is_not_sealed_by_the_next_row(world):
    open_ledger, run, anchor = world
    ledger = _started(open_ledger)
    before = anchor.read_bytes()
    _rewrite_first_plain_row(run)

    with pytest.raises(LedgerAnchorError) as raised:
        _row(ledger, "ordinary")
    saved = run("SELECT id, current_hash, reason FROM ledger_entries ORDER BY id DESC LIMIT 1")[0]
    assert saved[2] == "ordinary"
    assert f"entry {saved[0]} " in str(raised.value) and saved[1] in str(raised.value)
    assert anchor.read_bytes() == before
    result = ledger.verify_chain(mode="audit")
    assert [v.split(" (")[0].split(": ")[1] for v in result["violations"]] == ["TRUNCATED"], result

    count = run("SELECT COUNT(*) FROM ledger_entries")
    with pytest.raises(LedgerAnchorError, match="Refusing to start"):
        open_ledger()
    assert run("SELECT COUNT(*) FROM ledger_entries") == count
    assert anchor.read_bytes() == before


def test_a_lagging_standby_is_refused_at_start_and_at_the_next_row(world):
    open_ledger, run, anchor = world
    ledger = _started(open_ledger)
    before = anchor.read_bytes()
    _drop_last(run, 2)
    with pytest.raises(LedgerAnchorError, match="2 row.s. are missing from the tail"):
        open_ledger()
    with pytest.raises(LedgerAnchorError, match="1 row.s. are missing from the tail"):
        _row(ledger)
    assert anchor.read_bytes() == before


@pytest.mark.parametrize("content", ["not an anchor\n", "{}", None])
def test_an_unreadable_or_altered_anchor_is_left_alone(world, content):
    open_ledger, _, anchor = world
    ledger = _started(open_ledger)
    if content is None:
        altered = json.loads(anchor.read_text())
        altered["entries"] = 1
        content = json.dumps(altered)
    anchor.write_text(content)
    with pytest.raises(LedgerAnchorError):
        _row(ledger)
    with pytest.raises(LedgerAnchorError):
        open_ledger()
    assert anchor.read_text() == content


def test_a_missing_anchor_is_made_only_for_the_first_write(world, monkeypatch):
    open_ledger, run, anchor = world
    ledger = open_ledger()             # an empty ledger: the markers are the first writes
    assert tc.read_head_anchor(str(anchor))["entries"] == 2
    anchor.unlink()
    with pytest.raises(LedgerAnchorError, match="no anchor file"):
        _row(ledger)
    assert not anchor.exists()
    with pytest.raises(LedgerAnchorError, match="no anchor file"):
        open_ledger()
    assert not anchor.exists()


def test_a_first_write_with_no_marker_row_is_sealed(world, monkeypatch):
    open_ledger, _, anchor = world
    ledger = open_ledger(append_policy_marker=False)
    assert not anchor.exists()
    assert _row(ledger)
    assert tc.read_head_anchor(str(anchor))["entries"] == 1


def test_a_failover_with_every_row_and_the_anchor_goes_on(world):
    open_ledger, _, anchor = world
    _started(open_ledger).close()
    again = open_ledger()
    assert _row(again)
    assert again.verify_chain()["ok"]
    assert tc.read_head_anchor(str(anchor))["entries"] == 6


def test_rows_added_by_a_program_without_the_anchor_are_sealed_with_the_next(world, monkeypatch):
    """The disclosed window: the comparison is of the sealed part of the chain."""
    open_ledger, _, anchor = world
    ledger = _started(open_ledger)
    monkeypatch.delenv(tc.HEAD_ANCHOR_ENV)
    assert _row(ledger)
    monkeypatch.setenv(tc.HEAD_ANCHOR_ENV, str(anchor))
    assert _row(ledger)
    assert tc.read_head_anchor(str(anchor))["entries"] == 7


def test_a_rotated_key_seals_when_the_old_one_is_still_trusted(world, monkeypatch):
    open_ledger, _, anchor = world
    ledger = _started(open_ledger)
    monkeypatch.setenv(att.ENV_KEY, "the-next-key")
    with pytest.raises(LedgerAnchorError, match="does not hold"):
        _row(ledger)
    monkeypatch.setenv("ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS", _KEY)
    assert _row(ledger)
    assert tc.read_head_anchor(str(anchor))["key_fingerprint"] == att.key_fingerprint(b"the-next-key")


def test_boots_and_writers_at_the_same_time_raise_no_false_alarm(world):
    open_ledger, _, anchor = world
    errors = []

    def work():
        try:
            ledger = open_ledger()
            for _ in range(8):
                assert _row(ledger)
        except Exception as exc:
            errors.append(repr(exc))

    threads = [threading.Thread(target=work) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    result = open_ledger().verify_chain()
    assert result["ok"] and result["entries"] == 2 + 6 * 8


def test_the_audit_opener_reports_the_mismatch_instead_of_refusing(world):
    open_ledger, run, anchor = world
    _started(open_ledger).close()
    _drop_last(run, 1)
    ledger = open_ledger(append_policy_marker=False, read_only=True)
    result = ledger.verify_chain(mode="audit")
    assert "TRUNCATED" in result["violations"][0]


def _reseal(open_ledger, *args):
    return subprocess.run(
        [sys.executable, os.path.join(_APP, "scripts", "accept_and_reseal_anchor.py"), *args],
        capture_output=True, text=True, env={
            **os.environ, "POSTGRES_HOST": str(PG_CONFIG["host"]),
            "POSTGRES_PORT": str(PG_CONFIG["port"]), "POSTGRES_DB": open_ledger.dbname,
            "POSTGRES_USER": PG_CONFIG["user"], "POSTGRES_PASSWORD": PG_CONFIG["password"]})


def test_a_person_accepts_a_shorter_chain_and_it_stays_on_the_record(world):
    open_ledger, run, anchor = world
    _started(open_ledger).close()
    old = anchor.read_bytes()
    sealed = json.loads(old)
    _drop_last(run, 2)

    shown = _reseal(open_ledger, "--show")
    assert shown.returncode == 1 and "2 row(s) are missing" in shown.stdout
    assert _reseal(open_ledger, "--by", "ops:m.alvarez").returncode == 2
    assert anchor.read_bytes() == old

    done = _reseal(open_ledger, "--by", "ops:m.alvarez", "--reason", "failover")
    assert done.returncode == 0, done.stdout + done.stderr
    kept = [p for p in anchor.parent.iterdir() if ".superseded-" in p.name]
    assert [p.read_bytes() for p in kept] == [old]

    ledger = open_ledger()
    assert _row(ledger)
    result = ledger.verify_chain()
    assert result["ok"]
    assert len(result["resealed"]) == 1 and "ops:m.alvarez: failover" in result["resealed"][0]
    columns = ", ".join(tc.SHIPPED_COLUMNS)
    row = dict(zip(tc.SHIPPED_COLUMNS, run(
        f"SELECT {columns} FROM ledger_entries WHERE record_kind = 'anchor_reseal'")[0]))
    assert (row["data"]["old_head"], row["data"]["old_entries"]) == (sealed["head"], sealed["entries"])
    assert row["data"]["entries_found"] == sealed["entries"] - 2
    assert row["authorized_by"] == "ops:m.alvarez" and row["authorized_by_sig"]
    assert tc.recompute_current_hash(row) == row["current_hash"]
    row["data"]["why"] = "something else"
    assert tc.recompute_current_hash(row) != row["current_hash"]

    again = _reseal(open_ledger, "--by", "ops:m.alvarez", "--reason", "again")
    assert again.returncode == 0 and "nothing written" in again.stdout
    assert run("SELECT COUNT(*) FROM ledger_entries WHERE record_kind = 'anchor_reseal'") == [(1,)]


def test_an_existing_ledger_is_given_an_anchor_by_a_person_once(world, monkeypatch):
    open_ledger, _, anchor = world
    monkeypatch.delenv(tc.HEAD_ANCHOR_ENV)
    _started(open_ledger).close()
    monkeypatch.setenv(tc.HEAD_ANCHOR_ENV, str(anchor))
    with pytest.raises(LedgerAnchorError, match="no anchor file"):
        open_ledger()
    done = _reseal(open_ledger, "--by", "ops:m.alvarez", "--reason", "first anchor")
    assert done.returncode == 0 and "there was none" in done.stdout, done.stdout + done.stderr
    assert _row(open_ledger())


def test_deferring_the_start_up_check_does_not_defer_the_guard(world):
    open_ledger, run, anchor = world
    _started(open_ledger).close()
    before = anchor.read_bytes()
    _drop_last(run, 1)
    ledger = open_ledger(append_policy_marker=False, defer_anchor_check=True)
    with pytest.raises(LedgerAnchorError):
        _row(ledger)      # back to the sealed count, but not to the sealed head
    assert anchor.read_bytes() == before


def test_the_worker_gives_the_job_back_and_stops(monkeypatch):
    import sentinel_worker
    from queue_schema import Outcome

    class _Harness:
        cassette = ledger = None

        def process(self, episode, issue_count):
            raise LedgerAnchorError("the ledger does not match its head anchor")

    class _Queue:
        prefix = "q"
        calls = []

        def claim(self, worker_id, wait_timeout_s):
            self.calls.append("claim")
            return SimpleNamespace(id="j", payload={}, attempt=1)

        def fail(self, job, reason, detail, **kw):
            self.calls.append("fail")
            return Outcome.OK, 0

        def ack(self, job):
            self.calls.append("ack")
            return Outcome.OK

        def reap_expired(self):
            return {"requeued": 0, "dead": 0, "orphaned": 0}

    monkeypatch.setattr(sentinel_worker, "_payload_to_episode",
                        lambda cassette, payload: (SimpleNamespace(episode_id="e", domain="d"), 1))
    queue = _Queue()
    worker = sentinel_worker.SentinelWorker(
        sentinel_worker.GovernanceHarnessJobAdapter(_Harness()), queue)
    with pytest.raises(LedgerAnchorError):
        worker.run_forever()
    assert queue.calls == ["claim", "fail"]
