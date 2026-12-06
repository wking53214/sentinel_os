"""
test_ledger_read_only_audit -- the audit path must work on a server that refuses writes.

scripts/verify_ledger.py used to run the ledger's one-off privileged setup (create table,
immutability triggers, runtime password) on every start. On a hot standby that setup fails
with "cannot execute CREATE TABLE in a read-only transaction", so the ledger could not be
verified from a standby copy without promoting it first. A database set read-only fails the
same way, so it stands in for a standby here and needs no second server.

Requires a live Postgres (PG_CONFIG in Tests/conftest.py) whose user may create databases. It
carries no skip marker: the repository's ratchet forbids new skip sites, and CI has Postgres.
"""

import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import psycopg2
import pytest

from Tests.conftest import PG_CONFIG
from governance.ledger_postgres import PostgreSQLLedger



def _admin():
    conn = psycopg2.connect(connect_timeout=2, **PG_CONFIG)
    conn.autocommit = True
    return conn


@pytest.fixture
def read_only_db():
    name = f"ro_audit_{uuid.uuid4().hex[:8]}"
    admin = _admin()
    with admin.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{name}"')
    try:
        # A normal first boot builds the schema, the triggers and the runtime role's access.
        PostgreSQLLedger(**{**PG_CONFIG, "dbname": name}).close()
        with admin.cursor() as cur:
            cur.execute(f'ALTER DATABASE "{name}" SET default_transaction_read_only = on')
        yield {**PG_CONFIG, "dbname": name}
    finally:
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def test_read_only_audit_opens_and_verifies_on_a_server_that_refuses_writes(read_only_db):
    ledger = PostgreSQLLedger(**read_only_db, append_policy_marker=False, read_only=True)
    try:
        result = ledger.verify_chain(mode="audit")
    finally:
        ledger.close()
    assert result["ok"] is True, result


def test_a_writer_still_fails_loudly_on_a_server_that_refuses_writes(read_only_db):
    # read_only is opt-in: a worker pointed at a standby must not start silently.
    with pytest.raises(psycopg2.Error):
        PostgreSQLLedger(**read_only_db)


def test_read_only_flag_changes_nothing_on_a_server_that_accepts_writes():
    name = f"ro_audit_{uuid.uuid4().hex[:8]}"
    admin = _admin()
    with admin.cursor() as cur:
        cur.execute(f'CREATE DATABASE "{name}"')
    try:
        ledger = PostgreSQLLedger(**{**PG_CONFIG, "dbname": name}, append_policy_marker=False, read_only=True)
        try:
            with ledger.pool.getconn() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass('ledger_entries') IS NOT NULL")
                    assert cur.fetchone()[0] is True, "setup must still run when writes are accepted"
                conn.rollback()
        finally:
            ledger.close()
    finally:
        with admin.cursor() as cur:
            cur.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()
