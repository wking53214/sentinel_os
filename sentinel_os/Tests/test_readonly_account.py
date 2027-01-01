"""Programs that only read the ledger hold a login that can only read it.

The twin shipper used the runtime account, which can add rows. The hash chain is
unkeyed, so that login was enough to add a false record that verifies. It now
uses an account with SELECT alone, and refuses any login that could do more.

Requires a live Postgres (PG_CONFIG in Tests/conftest.py) whose user may create
databases and roles.
"""
import os
import uuid

import psycopg2
import pytest

from Tests.conftest import PG_CONFIG
from Tests.test_runtime_only_writer import _bootstrap, _connect, _open, _writer, db, empty  # noqa: F401
from governance import readonly_account
from governance.ledger_locks import reader_problems

PASSWORD = "ro-pw"


@pytest.fixture
def account(db, monkeypatch):  # noqa: F811
    """A read-only account of this test's own, made by the bootstrap."""
    name, run = db
    account = f"ro_{uuid.uuid4().hex[:8]}"
    monkeypatch.setenv(readonly_account.ENV_USER, account)
    monkeypatch.setenv(readonly_account.ENV_PASSWORD, PASSWORD)
    done, record = _bootstrap(name)
    assert done.returncode == 0, record
    assert record["readonly_account"] == account
    assert set(record["added"]) == {f"account {account}", f"grant SELECT on ledger_entries to {account}",
                                    f"grant USAGE on schema public to {account}"}
    yield account
    run(f"DROP OWNED BY {account}")
    run(f"DROP ROLE {account}")


@pytest.fixture
def shipper(db, monkeypatch):  # noqa: F811
    import twin_shipper
    monkeypatch.setenv("POSTGRES_HOST", str(PG_CONFIG["host"]))
    monkeypatch.setenv("POSTGRES_PORT", str(PG_CONFIG["port"]))
    monkeypatch.setenv("POSTGRES_DB", db[0])
    return twin_shipper


ATTACKS = [
    "INSERT INTO ledger_entries (record_kind, previous_hash, current_hash) VALUES ('contract_deletion', 'x', 'y')",
    "UPDATE ledger_entries SET reason = 'x'",
    "DELETE FROM ledger_entries",
    "TRUNCATE ledger_entries",
    "ALTER TABLE ledger_entries DISABLE TRIGGER ALL",
    "SELECT nextval('ledger_entries_id_seq')",
    "SELECT setval('ledger_entries_id_seq', 1)",
    "CREATE TABLE public.mine (x int)",
    "GRANT INSERT ON ledger_entries TO CURRENT_USER",
    "SET ROLE ledger_reader",
]


@pytest.mark.parametrize("attack", ATTACKS)
def test_the_read_only_account_reads_and_does_nothing_else(db, account, attack):  # noqa: F811
    name, run = db
    _open(name).close()
    conn = _connect(name, user=account, password=PASSWORD)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM ledger_entries")
    assert cur.fetchone()[0] >= 1
    if attack.startswith("GRANT"):
        cur.execute(attack)  # PostgreSQL warns that nothing was granted
        assert run("SELECT has_table_privilege(%s, 'ledger_entries', 'INSERT')", account) == [(False,)]
    else:
        with pytest.raises(psycopg2.errors.InsufficientPrivilege):
            cur.execute(attack)
    conn.close()


def test_a_second_bootstrap_changes_nothing(db, account):  # noqa: F811
    done, record = _bootstrap(db[0])
    assert done.returncode == 0 and (record["added"], record["removed"]) == ([], [])


def test_without_its_password_the_account_is_not_made_and_the_record_says_so(db, monkeypatch):  # noqa: F811
    account = f"ro_{uuid.uuid4().hex[:8]}"
    monkeypatch.delenv(readonly_account.ENV_PASSWORD, raising=False)
    done, record = _bootstrap(db[0], ICEBERG_LEDGER_READONLY_USER=account)
    assert done.returncode == 0 and record["readonly_account"].startswith("not set up")
    assert db[1]("SELECT 1 FROM pg_roles WHERE rolname = %s", account) == []


@pytest.mark.parametrize("over, why", [
    ({"ICEBERG_LEDGER_READONLY_USER": PG_CONFIG["user"]}, "both can write"),
    ({"ICEBERG_LEDGER_READONLY_USER": "ledger_reader"}, "both can write"),
    ({"ICEBERG_LEDGER_READONLY_PASSWORD": PG_CONFIG["password"]}, "could log in as that account"),
    ({"ICEBERG_LEDGER_READONLY_PASSWORD": "ledger_reader_test_pw"}, "could log in as that account"),
])
def test_bootstrap_refuses_an_account_or_password_that_can_write(db, over, why):  # noqa: F811
    done, record = _bootstrap(db[0], **{"ICEBERG_LEDGER_READONLY_PASSWORD": PASSWORD, **over})
    assert done.returncode == 1 and why in record["reason"]
    assert PASSWORD not in done.stdout + done.stderr


@pytest.mark.parametrize("grant, found", [
    ("GRANT INSERT ON ledger_entries TO {a}", "allowed to add rows"),
    ("GRANT INSERT (reason) ON ledger_entries TO {a}", "allowed to add rows"),
    ("GRANT USAGE ON SEQUENCE ledger_entries_id_seq TO {a}", "sequence that numbers the rows"),
    ("GRANT ledger_reader TO {a}", "a member of ledger_reader, which is allowed to add rows"),
    ("ALTER ROLE {a} NOINHERIT; GRANT ledger_reader TO {a}", "a member of ledger_reader"),
    ("GRANT UPDATE ON ledger_entries TO {a}", "granted UPDATE"),
    ("ALTER ROLE {a} SUPERUSER", "a superuser"),
])
def test_an_account_that_gained_a_right_is_refused_by_the_shipper_and_the_bootstrap(
        db, account, shipper, monkeypatch, grant, found):  # noqa: F811
    name, run = db
    shipper._ledger_conn().close()
    run(grant.format(a=account))
    with pytest.raises(RuntimeError, match=found):
        shipper._ledger_conn()
    monkeypatch.setenv(readonly_account.ENV_PASSWORD, "another")
    done, record = _bootstrap(name)
    assert done.returncode == 1 and found in record["reason"]
    _connect(name, user=account, password=PASSWORD).close()  # its password was not changed


def test_the_shipper_does_not_fall_back_to_an_account_that_can_write(db, shipper, monkeypatch):  # noqa: F811
    monkeypatch.delenv(readonly_account.ENV_PASSWORD, raising=False)
    with pytest.raises(RuntimeError, match="ICEBERG_LEDGER_READONLY_PASSWORD is not set"):
        shipper._ledger_conn()
    monkeypatch.setenv(readonly_account.ENV_USER, os.environ["ICEBERG_LEDGER_RUNTIME_USER"])
    monkeypatch.setenv(readonly_account.ENV_PASSWORD, os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"])
    with pytest.raises(RuntimeError, match="allowed to add rows"):
        shipper._ledger_conn()


def test_the_runtime_account_can_still_add_rows(db):  # noqa: F811
    """The check tells the two accounts apart; the writer's own rights have not moved."""
    _open(db[0]).close()
    conn = _writer(db[0])
    assert reader_problems(conn.cursor()) == [
        "allowed to add rows to ledger_entries", "allowed to use the sequence that numbers the rows"]
    conn.close()
