"""
test_ledger_locks -- start-up and verify_chain prove the append-only locks and the account.

Before, start-up looked for three trigger names and compared the runtime account with a
superuser flag and the owner's name. A lock that was switched off, emptied, made conditional
or sitting on another table still satisfied it, and so did an account that reached the
owner's rights through membership. Each case here is one of those.

Requires a live Postgres (PG_CONFIG in Tests/conftest.py) whose user may create databases
and roles. Every case gets a database of its own.
"""

import uuid

import psycopg2
import pytest

from Tests.conftest import PG_CONFIG
from governance.ledger_locks import LOCKS, account_problems, lock_problems, shipped_function_bodies
from governance.ledger_postgres import GovernanceDecisionRecord, PostgreSQLLedger


def _connect(dbname=PG_CONFIG["dbname"], **over):
    conn = psycopg2.connect(connect_timeout=2, **{**PG_CONFIG, "dbname": dbname, **over})
    conn.autocommit = True
    return conn


@pytest.fixture
def db():
    """A database whose ledger has been started once, as (dbname, run-as-owner)."""
    name = f"locks_{uuid.uuid4().hex[:8]}"
    admin = _connect()
    admin.cursor().execute(f'CREATE DATABASE "{name}"')
    try:
        PostgreSQLLedger(**{**PG_CONFIG, "dbname": name}).close()
        owner = _connect(name)
        yield name, owner.cursor().execute
        owner.close()
    finally:
        admin.cursor().execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


@pytest.fixture
def role(db):
    """A login role that holds exactly what ledger_reader holds, removed afterwards."""
    name, run = db
    role = f"locks_{uuid.uuid4().hex[:8]}"
    run(f"CREATE ROLE {role} LOGIN PASSWORD 'pw'")
    run(f"GRANT ledger_reader TO {role}")
    yield role
    for dbname in (name, PG_CONFIG["dbname"]):
        conn = _connect(dbname)
        conn.cursor().execute(f"DROP OWNED BY {role}")
        conn.close()
    run(f"DROP ROLE {role}")


def _start(name, **over):
    PostgreSQLLedger(**{**PG_CONFIG, "dbname": name}, **over).close()


def test_the_shipped_file_defines_every_function_the_locks_call():
    assert set(shipped_function_bodies()) == {function for function, _ in LOCKS.values()}


def test_an_untouched_ledger_starts_again_and_reports_no_problem(db):
    name, _ = db
    _start(name)
    with _connect(name) as conn:
        assert lock_problems(conn.cursor()) == []


@pytest.mark.parametrize("lock", sorted(LOCKS))
def test_a_lock_that_is_switched_off_stops_the_start_and_is_named(db, lock):
    name, run = db
    run(f"ALTER TABLE ledger_entries DISABLE TRIGGER {lock}")
    with pytest.raises(RuntimeError, match=f"{lock} is switched off"):
        _start(name)
    run(f"ALTER TABLE ledger_entries ENABLE TRIGGER {lock}")
    _start(name)


def test_a_replica_only_lock_counts_as_switched_off(db):
    name, run = db
    run("ALTER TABLE ledger_entries ENABLE REPLICA TRIGGER prevent_ledger_update")
    with pytest.raises(RuntimeError, match="prevent_ledger_update is switched off"):
        _start(name)


def test_a_lock_whose_function_was_emptied_stops_the_start(db):
    name, run = db
    run("CREATE OR REPLACE FUNCTION block_ledger_update() RETURNS TRIGGER AS "
        "$$ BEGIN RETURN NEW; END; $$ LANGUAGE plpgsql")
    with pytest.raises(RuntimeError, match="the text of block_ledger_update"):
        _start(name)


def test_a_lock_that_calls_another_function_stops_the_start(db):
    name, run = db
    run("CREATE SCHEMA other")
    run("CREATE FUNCTION other.block_ledger_delete() RETURNS TRIGGER AS "
        "$$ BEGIN RETURN OLD; END; $$ LANGUAGE plpgsql")
    run("DROP TRIGGER prevent_ledger_delete ON ledger_entries")
    run("CREATE TRIGGER prevent_ledger_delete BEFORE DELETE ON ledger_entries "
        "FOR EACH ROW EXECUTE FUNCTION other.block_ledger_delete()")
    with pytest.raises(RuntimeError, match=r"calls other\.block_ledger_delete"):
        _start(name)


@pytest.mark.parametrize("clause, message", [
    ("BEFORE UPDATE ON ledger_entries FOR EACH ROW WHEN (OLD.id < 0)", "has a condition"),
    ("BEFORE UPDATE OF node ON ledger_entries FOR EACH ROW", "has a condition or column list"),
    ("BEFORE INSERT ON ledger_entries FOR EACH ROW", "does not fire on the operation"),
    ("AFTER UPDATE ON ledger_entries FOR EACH ROW", "does not fire on the operation"),
])
def test_a_lock_that_does_not_always_fire_stops_the_start(db, clause, message):
    name, run = db
    run("DROP TRIGGER prevent_ledger_update ON ledger_entries")
    run(f"CREATE TRIGGER prevent_ledger_update {clause} EXECUTE FUNCTION block_ledger_update()")
    with pytest.raises(RuntimeError, match=message):
        _start(name)


def test_locks_on_a_look_alike_table_do_not_count(db):
    name, run = db
    run("CREATE SCHEMA other")
    run("CREATE TABLE other.ledger_entries (id int)")
    for lock, (function, _) in LOCKS.items():
        run(f"DROP TRIGGER {lock} ON public.ledger_entries")
        event = "insert" if lock == "check_ledger_link" else lock.rsplit("_", 1)[1]
        scope = "STATEMENT" if event == "truncate" else "ROW"
        run(f"CREATE TRIGGER {lock} BEFORE {event} ON other.ledger_entries "
            f"FOR EACH {scope} EXECUTE FUNCTION {function}()")
    with _connect(name) as conn:
        assert lock_problems(conn.cursor()) == [
            f"{lock} is missing from public.ledger_entries" for lock in LOCKS]
    _start(name)  # absent locks are installed, on the real table
    with _connect(name) as conn:
        assert lock_problems(conn.cursor()) == []


def test_a_name_that_resolves_to_another_table_stops_the_start(db):
    name, run = db
    run("CREATE SCHEMA other")
    run("CREATE TABLE other.ledger_entries (LIKE public.ledger_entries INCLUDING ALL)")
    run(f'ALTER DATABASE "{name}" SET search_path = other, public')
    with pytest.raises(RuntimeError, match="does not resolve to public.ledger_entries"):
        _start(name)


def test_replication_mode_stops_the_start(db):
    name, run = db
    run(f'ALTER DATABASE "{name}" SET session_replication_role = replica')
    with pytest.raises(RuntimeError, match="session_replication_role=replica"):
        _start(name)


def test_a_restricted_account_starts(db, role):
    name, _ = db
    _start(name, runtime_user=role, runtime_password="pw")
    with _connect(name, user=role, password="pw") as conn:
        assert account_problems(conn.cursor()) == []


@pytest.mark.parametrize("grant, message", [
    ("GRANT UPDATE ON ledger_entries TO {role}", "granted UPDATE on ledger_entries"),
    ("GRANT UPDATE (reason) ON ledger_entries TO {role}", "granted UPDATE on ledger_entries"),
    ("GRANT DELETE, TRUNCATE ON ledger_entries TO {role}", "granted DELETE, TRUNCATE"),
    ("GRANT TRIGGER ON ledger_entries TO {role}", "granted TRIGGER"),
    ("GRANT DELETE ON ledger_entries TO PUBLIC", "granted DELETE"),
    ("ALTER ROLE {role} CREATEROLE", "CREATEROLE"),
    ("ALTER FUNCTION block_ledger_delete() OWNER TO {role}", "owner of a function"),
    ("ALTER SCHEMA public OWNER TO {role}", "owner of the schema"),
])
def test_an_account_that_holds_more_than_read_and_add_is_refused(db, role, grant, message):
    name, run = db
    run(grant.format(role=role))
    try:
        with pytest.raises(RuntimeError, match=message):
            _start(name, runtime_user=role, runtime_password="pw")
    finally:
        run("ALTER SCHEMA public OWNER TO pg_database_owner")
        run("ALTER FUNCTION block_ledger_delete() OWNER TO CURRENT_USER")


@pytest.mark.parametrize("inherit", ["INHERIT", "NOINHERIT"])
def test_a_member_of_the_owner_account_is_refused(db, role, inherit):
    # Through a second account, and with NOINHERIT the right needs a SET ROLE first.
    name, run = db
    owner, between = f"{role}_owner", f"{role}_between"
    run(f"CREATE ROLE {owner}")
    run(f"CREATE ROLE {between}")
    try:
        run(f"ALTER TABLE ledger_entries OWNER TO {owner}")
        run(f"GRANT {owner} TO {between}")
        run(f"ALTER ROLE {role} {inherit}")
        run(f"GRANT {between} TO {role}")
        with pytest.raises(RuntimeError, match=rf"a member of {owner}, which is the table owner"):
            _start(name, runtime_user=role, runtime_password="pw")
    finally:
        run("ALTER TABLE ledger_entries OWNER TO CURRENT_USER")
        run(f"DROP ROLE {between}")
        run(f"DROP OWNED BY {owner}")
        run(f"DROP ROLE {owner}")


def test_verify_chain_reports_a_lock_that_was_switched_off_after_the_start(db):
    name, run = db
    ledger = PostgreSQLLedger(**{**PG_CONFIG, "dbname": name})
    try:
        assert ledger.verify_chain(mode="audit")["ok"] is True
        run("ALTER TABLE ledger_entries DISABLE TRIGGER prevent_ledger_truncate")
        result = ledger.verify_chain(mode="audit")
        assert result["ok"] is False
        assert result["violations"] == [
            "Ledger: UNLOCKED (prevent_ledger_truncate is switched off)"]
        with pytest.raises(Exception, match="UNLOCKED"):
            ledger.verify_chain()
    finally:
        ledger.close()


def test_verify_chain_reports_a_right_the_account_gained_after_the_start(db):
    name, run = db
    ledger = PostgreSQLLedger(**{**PG_CONFIG, "dbname": name})
    try:
        ledger.append_decision(GovernanceDecisionRecord(
            action_type="governance_check", node="n", cassette_version="v", input_data={"a": 1},
            policy_parameters={"t": 1}, reasoning="r", output={"approved": False}))
        run("GRANT DELETE ON ledger_entries TO ledger_reader")
        violations = ledger.verify_chain(mode="audit")["violations"]
        assert violations == [
            "Ledger: UNLOCKED (the runtime account is granted DELETE on ledger_entries)"]
    finally:
        ledger.close()


def test_the_audit_opener_reports_an_unlocked_ledger_and_can_add_nothing(db):
    """scripts/verify_ledger.py is how an operator finds out which lock is off,
    so it opens the ledger, repairs nothing and cannot write to it."""
    name, run = db
    run("ALTER TABLE ledger_entries DISABLE TRIGGER prevent_ledger_update")
    ledger = PostgreSQLLedger(**{**PG_CONFIG, "dbname": name},
                              append_policy_marker=False, read_only=True)
    try:
        result = ledger.verify_chain(mode="audit")
        assert result["ok"] is False
        assert "prevent_ledger_update is switched off" in result["violations"][0]
        assert not ledger.append("threshold_adjust", "n", 0.1, 0.2, "r", {})
        assert ledger.verify_chain(mode="audit")["entries"] == result["entries"]
    finally:
        ledger.close()
    with pytest.raises(RuntimeError, match="prevent_ledger_update is switched off"):
        _start(name)
