"""The sealed demographic channel opens without the database owner's login.

obligation_sweep.py used to give the channel the owner's password at every run.
scripts/bootstrap_ledger.py now makes the table and its restricted account, and
the sweep holds only that account.

Requires a live Postgres (PG_CONFIG in Tests/conftest.py) whose user may create
databases and roles.
"""
import os
import uuid

import psycopg2
import pytest

import obligation_sweep
from sealed_demographic_channel import SOURCE_SELF_REPORTED, SealedDemographicChannel
from Tests.conftest import PG_CONFIG
from Tests.test_runtime_only_writer import _bootstrap, _connect, db, empty  # noqa: F401

PASSWORD = "sealed-pw"
LOGIN = {"SEALED_CHANNEL_RUNTIME_USER": "sealed_channel_writer",
         "SEALED_CHANNEL_RUNTIME_PASSWORD": PASSWORD}
# This process holds the tests' signing key, which a production bootstrap refuses.
SETUP = {**LOGIN, "FORTRESS_ENV": None}


@pytest.fixture
def sealed(db, monkeypatch):  # noqa: F811
    """A database the bootstrap set up, in production, with no owner login here."""
    done, record = _bootstrap(db[0], **LOGIN)
    assert done.returncode == 0, done.stdout + done.stderr
    assert record["sealed_channel_account"] == "sealed_channel_writer"
    assert "grant INSERT on protected_characteristic_estimates to sealed_channel_writer" in record["added"]
    monkeypatch.setenv("FORTRESS_ENV", "production")
    for name in ("POSTGRES_PASSWORD", "PGPASSWORD"):
        monkeypatch.delenv(name, raising=False)
    for name, value in LOGIN.items():
        monkeypatch.setenv(name, value)
    return db


def _open(name, **over):
    return SealedDemographicChannel(host=PG_CONFIG["host"], port=PG_CONFIG["port"], dbname=name, **over)


def test_the_channel_works_in_production_with_its_own_login_only(sealed):
    for _ in range(2):  # a first start, then a restart
        channel = _open(sealed[0])
        channel.record_estimate("s1", SOURCE_SELF_REPORTED, {"white": 1.0}, cohort_key="c")
        assert channel.get_estimate_for_subject("s1").estimate == {"white": 1.0}
        channel.pool.closeall()


@pytest.mark.parametrize("attack", [
    "UPDATE protected_characteristic_estimates SET method = 'x'",
    "DELETE FROM protected_characteristic_estimates",
    "TRUNCATE protected_characteristic_estimates",
    "ALTER TABLE protected_characteristic_estimates DISABLE TRIGGER ALL",
    "SELECT * FROM ledger_entries",
    "INSERT INTO ledger_entries (record_kind, previous_hash, current_hash) VALUES ('x', 'y', 'z')",
    "CREATE TABLE public.mine (x int)",
    "ALTER ROLE sealed_channel_writer SUPERUSER",
    "SET ROLE ledger_reader",
])
def test_what_the_job_holds_cannot_change_history_or_reach_the_ledger(sealed, attack):
    conn = _connect(sealed[0], user="sealed_channel_writer", password=PASSWORD)
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        conn.cursor().execute(attack)
    conn.close()


def test_production_refuses_the_owner_login_passed_or_held(sealed, monkeypatch):
    with pytest.raises(RuntimeError, match="does not accept the database owner login"):
        _open(sealed[0], user=PG_CONFIG["user"], password=PG_CONFIG["password"])
    monkeypatch.setenv("POSTGRES_PASSWORD", "owner-secret")
    with pytest.raises(RuntimeError, match="POSTGRES_PASSWORD is set"):
        _open(sealed[0])


def test_a_database_not_set_up_is_refused_and_says_what_to_run(db, monkeypatch):  # noqa: F811
    _connect().cursor().execute(f"ALTER ROLE sealed_channel_writer PASSWORD '{PASSWORD}'") \
        if db[1]("SELECT 1 FROM pg_roles WHERE rolname = 'sealed_channel_writer'") \
        else db[1](f"CREATE ROLE sealed_channel_writer LOGIN PASSWORD '{PASSWORD}'")
    with pytest.raises(RuntimeError, match="not set up.*bootstrap_ledger.py"):
        _open(db[0], runtime_user="sealed_channel_writer", runtime_password=PASSWORD)


@pytest.mark.parametrize("change, undo, why", [
    ("GRANT SELECT ON ledger_entries TO sealed_channel_writer", None, "able to use ledger_entries"),
    ("GRANT DELETE ON protected_characteristic_estimates TO sealed_channel_writer", None, "change or erase"),
    ("ALTER TABLE protected_characteristic_estimates DISABLE TRIGGER prevent_pce_delete", None,
     "lock prevent_pce_delete is missing or off"),
    ("GRANT ledger_reader TO sealed_channel_writer", "REVOKE ledger_reader FROM sealed_channel_writer",
     "able to use ledger_entries"),
])
def test_an_account_or_table_that_drifted_is_refused(sealed, change, undo, why):
    name, run = sealed
    run(change)
    try:
        with pytest.raises(RuntimeError, match=why):
            _open(name)
    finally:
        if undo:
            run(undo)


def test_bootstrap_twice_changes_nothing_and_keeps_the_estimates(sealed):
    name, run = sealed
    _open(name).record_estimate("kept", SOURCE_SELF_REPORTED, {"white": 1.0})
    done, record = _bootstrap(name, **SETUP)
    assert done.returncode == 0 and (record["added"], record["removed"]) == ([], [])
    assert run("SELECT count(*) FROM protected_characteristic_estimates") == [(1,)]


def test_bootstrap_without_the_password_says_it_is_not_set_up(db):  # noqa: F811
    done, record = _bootstrap(db[0], SEALED_CHANNEL_RUNTIME_PASSWORD=None)
    assert done.returncode == 0 and record["sealed_channel_account"].startswith("not set up")


def test_bootstrap_refuses_the_ledger_writers_account_and_leaves_its_password(db):  # noqa: F811
    done, record = _bootstrap(db[0], SEALED_CHANNEL_RUNTIME_USER="ledger_reader",
                              SEALED_CHANNEL_RUNTIME_PASSWORD=f"new-{uuid.uuid4().hex}")
    assert done.returncode == 1 and "able to use ledger_entries" in record["reason"]
    _connect(db[0], user=os.environ["ICEBERG_LEDGER_RUNTIME_USER"],
             password=os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"]).close()


def test_bootstrap_refuses_a_shared_password(db):  # noqa: F811
    done, _ = _bootstrap(db[0], SEALED_CHANNEL_RUNTIME_PASSWORD=PG_CONFIG["password"])
    assert done.returncode == 2 and "another account's password" in done.stderr


def test_the_sweep_runs_in_production_on_the_two_restricted_logins(sealed, monkeypatch, capsys):
    """The real command, with the real channel; only the twin's answer is stubbed."""
    from governance import readonly_account
    name = sealed[0]
    done, _ = _bootstrap(name, ICEBERG_LEDGER_READONLY_PASSWORD="ro-pw", **SETUP)
    assert done.returncode == 0
    seen = {}

    def sweep(_twin, _replica, ledger_conn, channel, _profile):
        cur = ledger_conn.cursor()
        cur.execute("SELECT current_user")
        seen["ledger"] = cur.fetchone()[0]
        conn = channel.pool.getconn()
        cur = conn.cursor()
        cur.execute("SELECT current_user")
        seen["sealed"] = cur.fetchone()[0]
        channel.pool.putconn(conn)
        return []
    monkeypatch.setattr(obligation_sweep, "sweep", sweep)

    def main(user, password):
        dsn = f"host={PG_CONFIG['host']} port={PG_CONFIG['port']} dbname={name} user={user} password={password}"
        monkeypatch.setattr("sys.argv", [
            "obligation_sweep.py", "--ledger-dsn", dsn, "--receiver-url", "http://t", "--replica-id", "r",
            "--ship-token", "t", "--dry-run", "--sealed-channel-host", str(PG_CONFIG["host"]),
            "--sealed-channel-port", str(PG_CONFIG["port"]), "--sealed-channel-dbname", name])
        obligation_sweep.main()
    main(readonly_account.DEFAULT_USER, "ro-pw")
    assert seen == {"ledger": readonly_account.DEFAULT_USER, "sealed": "sealed_channel_writer"}
    with pytest.raises(RuntimeError, match="only reads the ledger"):
        main(PG_CONFIG["user"], PG_CONFIG["password"])
