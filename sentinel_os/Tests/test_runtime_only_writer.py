"""The writer runs without the database owner's login.

Provisioning (schema, triggers, grants, the runtime account's password) is
scripts/bootstrap_ledger.py's, once, as the owner. The ledger then opens with
the restricted runtime account only, proves the database is ready, and refuses
to start when it is not. Every attack here uses exactly what the writer holds:
the runtime account and its password.

Requires a live Postgres (PG_CONFIG in Tests/conftest.py) whose user may create
databases and roles. Every case gets a database of its own.
"""
import json
import os
import subprocess
import sys
import uuid

import psycopg2
import pytest
import yaml

import twin_custody as tc
from Tests.conftest import PG_CONFIG
from governance.ledger_locks import SERVER_ROLES, account_problems, lock_problems
from governance.ledger_postgres import PostgreSQLLedger

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_WHERE = {"host": PG_CONFIG["host"], "port": PG_CONFIG["port"]}


def _connect(dbname=PG_CONFIG["dbname"], **over):
    conn = psycopg2.connect(connect_timeout=2, **{**PG_CONFIG, "dbname": dbname, **over})
    conn.autocommit = True
    return conn


def _env(**over):
    """This process's environment with no owner login in it."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("POSTGRES_", "PG"))}
    env.update(POSTGRES_HOST=str(PG_CONFIG["host"]), POSTGRES_PORT=str(PG_CONFIG["port"]), **over)
    return {k: v for k, v in env.items() if v is not None}


def _bootstrap(name, **over):
    env = {"POSTGRES_USER": PG_CONFIG["user"], "POSTGRES_PASSWORD": PG_CONFIG["password"],
           "POSTGRES_DB": name, **over}
    run = subprocess.run([sys.executable, "scripts/bootstrap_ledger.py"], cwd=_APP,
                         env=_env(**env), capture_output=True, text=True, timeout=60)
    return run, (json.loads(run.stdout) if run.stdout.startswith("{") else None)


@pytest.fixture
def empty():
    """A database nothing has touched, as (dbname, run-as-owner)."""
    name = f"rto_{uuid.uuid4().hex[:8]}"
    admin = _connect()
    admin.cursor().execute(f'CREATE DATABASE "{name}"')
    owner = _connect(name)

    def run(sql, *args):
        cur = owner.cursor()
        cur.execute(sql, args or None)
        return cur.fetchall() if cur.description else None
    try:
        yield name, run
    finally:
        owner.close()
        admin.cursor().execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


@pytest.fixture
def db(empty):
    run, record = _bootstrap(empty[0])
    assert run.returncode == 0 and record["result"] == "ready", run.stdout + run.stderr
    return empty


@pytest.fixture
def role(db):
    name, run = db
    role = f"rto_{uuid.uuid4().hex[:8]}"
    run(f"CREATE ROLE {role} LOGIN PASSWORD 'pw'")
    run(f"GRANT ledger_reader TO {role}")
    yield role
    run(f"DROP OWNED BY {role}")
    run(f"DROP ROLE {role}")


def _open(name, **over):
    return PostgreSQLLedger(**_WHERE, dbname=name, **over)


def _writer(name):
    """A raw session with what a compromised writer holds, and nothing else."""
    return _connect(name, user=os.environ["ICEBERG_LEDGER_RUNTIME_USER"],
                    password=os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"])


def _append(ledger):
    return ledger.append("threshold_adjust", "n", 0.1, 0.2, "r", {})


# --- the normal path ----------------------------------------------------------

def test_a_writer_starts_and_works_with_the_runtime_account_only(db, tmp_path, monkeypatch, signs_through_signet):
    """In the production profile, with its anchor, and with no owner login."""
    name, run = db
    anchor = tmp_path / "ledger.anchor"
    signs_through_signet()
    monkeypatch.setenv("FORTRESS_ENV", "production")
    monkeypatch.setenv(tc.HEAD_ANCHOR_ENV, str(anchor))
    monkeypatch.delenv("ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE", raising=False)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    for _ in range(2):  # a first start, then a restart
        ledger = _open(name)
        assert _append(ledger)
        ledger.bind_cassette_version("d:c:1", "a" * 64, "b" * 64)
        result = ledger.verify_chain()
        ledger.close()
    assert result["ok"], result
    assert tc.read_head_anchor(str(anchor))["entries"] == result["entries"]
    # the first row, the attestation marker, is written by the runtime account
    assert run("SELECT record_kind FROM ledger_entries ORDER BY id LIMIT 1") == [("attestation_policy",)]


def test_the_runtime_account_given_as_the_login_is_not_an_owner_login(db, monkeypatch):
    """GovernanceHarness passes a login on as user/password; the worker gives
    it the runtime account's, and that provisions nothing."""
    name, _ = db
    monkeypatch.setattr(PostgreSQLLedger, "_provision", None)
    _open(name, user=os.environ["ICEBERG_LEDGER_RUNTIME_USER"],
          password=os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"]).close()


def test_the_worker_reads_only_the_runtime_login(monkeypatch):
    from sentinel_worker import _harness_config_from_env
    monkeypatch.setenv("POSTGRES_USER", "the-owner")
    monkeypatch.setenv("POSTGRES_PASSWORD", "the-owner-password")
    config = _harness_config_from_env()
    assert config["postgres_user"] == os.environ["ICEBERG_LEDGER_RUNTIME_USER"]
    assert "the-owner" not in repr(config)
    for var in ("ICEBERG_LEDGER_RUNTIME_USER", "ICEBERG_LEDGER_RUNTIME_PASSWORD"):
        with monkeypatch.context() as unset:
            unset.delenv(var)
            with pytest.raises(RuntimeError, match=var):
                _harness_config_from_env()


# --- no privileged way in, and no silent start --------------------------------

def test_an_unprovisioned_database_stops_the_writer_and_says_what_to_do(empty):
    name, run = empty
    with pytest.raises(RuntimeError, match="no ledger_entries table.*bootstrap_ledger.py"):
        _open(name)
    assert run("SELECT to_regclass('public.ledger_entries')") == [(None,)]


@pytest.mark.parametrize("damage, message", [
    ("REVOKE INSERT ON ledger_entries FROM ledger_reader", "may not INSERT"),
    ("REVOKE SELECT ON ledger_entries FROM ledger_reader", "may not SELECT"),
    ("REVOKE USAGE ON SEQUENCE ledger_entries_id_seq FROM ledger_reader", "may not use the sequence"),
    ("ALTER TABLE ledger_entries DROP COLUMN shuffle_seed", "no column shuffle_seed"),
    ("ALTER TABLE ledger_entries ALTER COLUMN authorized_by_sig TYPE varchar(64)",
     "authorized_by_sig still has an older type"),
    ("DROP INDEX idx_unique_observed_event_id", "recorded twice is absent"),
    ("DROP TRIGGER prevent_ledger_update ON ledger_entries", "prevent_ledger_update is missing"),
])
def test_what_is_missing_is_named_and_a_second_bootstrap_restores_it(db, damage, message):
    name, run = db
    run(damage)
    with pytest.raises(RuntimeError, match=message):
        _open(name)
    done, record = _bootstrap(name)
    assert done.returncode == 0 and record["added"], done.stdout + done.stderr
    _open(name).close()


@pytest.mark.parametrize("damage, message", [
    ("ALTER TABLE ledger_entries ALTER COLUMN id DROP DEFAULT", "lost its default"),
    ("ALTER TABLE ledger_entries ENABLE ROW LEVEL SECURITY", "row level security"),
    ("DROP INDEX idx_unique_observed_event_id; CREATE INDEX idx_unique_observed_event_id "
     "ON ledger_entries (id)", "recorded twice is absent"),
])
def test_what_bootstrap_does_not_restore_is_never_called_ready(db, damage, message):
    name, run = db
    run(damage)
    with pytest.raises(RuntimeError, match=message):
        _open(name)
    done, record = _bootstrap(name)
    assert done.returncode == 1 and message in record["reason"]


def test_a_wrong_runtime_password_is_a_clear_refusal(db):
    with pytest.raises(RuntimeError, match="Cannot connect to the ledger as the runtime account"):
        _open(db[0], runtime_password="not-it")


def test_a_writer_does_not_start_on_a_server_that_refuses_writes(db):
    name, run = db
    run(f'ALTER DATABASE "{name}" SET default_transaction_read_only = on')
    with pytest.raises(RuntimeError, match="accepts no writes"):
        _open(name)
    _open(name, read_only=True, append_policy_marker=False).close()


def test_production_refuses_the_owner_login_used_or_only_held(db, tmp_path, monkeypatch, signs_through_signet):
    name, _ = db
    signs_through_signet()
    monkeypatch.setenv("FORTRESS_ENV", "production")
    monkeypatch.setenv(tc.HEAD_ANCHOR_ENV, str(tmp_path / "ledger.anchor"))
    monkeypatch.delenv("ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE", raising=False)
    monkeypatch.delenv("POSTGRES_PASSWORD", raising=False)
    monkeypatch.delenv("POSTGRES_USER", raising=False)
    refused = pytest.raises(RuntimeError, match="^Security Exception: .*database owner login")
    with refused:
        PostgreSQLLedger(**{**PG_CONFIG, "dbname": name})
    monkeypatch.setenv("POSTGRES_PASSWORD", PG_CONFIG["password"])
    with refused:
        _open(name)
    # an audit opener can write nothing, and the same variables may hold the runtime login
    _open(name, read_only=True, append_policy_marker=False).close()
    # calling it something else does not help
    monkeypatch.setenv("POSTGRES_USER", os.environ["ICEBERG_LEDGER_RUNTIME_USER"])
    with refused:
        _open(name)
    monkeypatch.setenv("POSTGRES_PASSWORD", os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"])
    _open(name).close()
    monkeypatch.setenv("PGPASSWORD", PG_CONFIG["password"])
    with refused:
        _open(name)


# --- a compromised writer, with everything it holds ---------------------------

@pytest.mark.parametrize("attack", [
    "UPDATE ledger_entries SET reason = 'x'",
    "DELETE FROM ledger_entries",
    "TRUNCATE ledger_entries",
    "INSERT INTO ledger_entries (id) VALUES (1) ON CONFLICT (id) DO UPDATE SET reason = 'x'",
    "ALTER TABLE ledger_entries DISABLE TRIGGER USER",
    "ALTER TABLE ledger_entries DISABLE TRIGGER prevent_ledger_update",
    "DROP TRIGGER prevent_ledger_update ON ledger_entries",
    "CREATE TRIGGER t BEFORE INSERT ON ledger_entries FOR EACH ROW EXECUTE FUNCTION block_ledger_update()",
    "CREATE RULE r AS ON INSERT TO ledger_entries DO INSTEAD NOTHING",
    "CREATE OR REPLACE FUNCTION block_ledger_update() RETURNS TRIGGER AS "
    "$$ BEGIN RETURN NEW; END; $$ LANGUAGE plpgsql",
    "DROP FUNCTION block_ledger_update() CASCADE",
    "SET session_replication_role = replica",
    "ALTER TABLE ledger_entries RENAME TO gone",
    "ALTER TABLE ledger_entries OWNER TO {me}",
    "ALTER TABLE ledger_entries ADD COLUMN x int",
    "DROP TABLE ledger_entries",
    "DROP INDEX idx_unique_observed_event_id",
    "SELECT setval('ledger_entries_id_seq', 1)",
    "GRANT {owner} TO {me}",
    "SET ROLE {owner}",
    "SET SESSION AUTHORIZATION {owner}",
    "ALTER ROLE {me} SUPERUSER",
    "ALTER ROLE {me} CREATEROLE",
    "ALTER ROLE {owner} PASSWORD 'mine'",
    "CREATE ROLE helper SUPERUSER",
    "CREATE FUNCTION public.f() RETURNS int LANGUAGE sql AS 'SELECT 1'",
    "CREATE SCHEMA mine",
    "CREATE EXTENSION dblink",
    "COPY ledger_entries TO PROGRAM 'cat'",
    "COPY (SELECT 1) TO '/tmp/rto_out'",
    "SELECT pg_read_file('/etc/passwd')",
    "SELECT rolpassword FROM pg_authid",
    "ALTER SYSTEM SET session_replication_role = replica",
])
def test_the_writers_own_login_cannot_do_it(db, attack):
    name, run = db
    ledger = _open(name)
    assert _append(ledger)
    ledger.close()
    me, owner = os.environ["ICEBERG_LEDGER_RUNTIME_USER"], PG_CONFIG["user"]
    before = run("SELECT id, current_hash, reason FROM ledger_entries ORDER BY id")
    conn = _writer(name)
    try:
        with pytest.raises((psycopg2.errors.InsufficientPrivilege, psycopg2.errors.InvalidParameterValue,
                            psycopg2.errors.RaiseException)):
            conn.cursor().execute(attack.format(me=me, owner=f'"{owner}"'))
    finally:
        conn.close()
    assert run("SELECT id, current_hash, reason FROM ledger_entries ORDER BY id") == before
    with _writer(name) as check:
        assert account_problems(check.cursor()) == [] == lock_problems(check.cursor())
    _open(name).close()


def test_granting_itself_a_right_gives_the_writer_nothing(db):
    """PostgreSQL answers this one with a warning and no effect, not an error."""
    name, _ = db
    with _writer(name) as conn:
        cur = conn.cursor()
        cur.execute("GRANT UPDATE, DELETE ON ledger_entries TO CURRENT_USER, PUBLIC")
        assert "no privileges were granted" in conn.notices[-1]
        assert account_problems(cur) == []


@pytest.mark.parametrize("number", ["-1", "1000000000", "DEFAULT"])
def test_the_writer_cannot_choose_the_number_of_a_row(db, number):
    """A forged row numbered below a marker would count as one written before its rule began,
    and one numbered far above would stay the last row for good."""
    name, run = db
    _open(name).close()
    conn = _writer(name)
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        conn.cursor().execute("INSERT INTO ledger_entries (id, reason, previous_hash, current_hash) "
                              f"VALUES ({number}, 'x', 'y', 'z')")
    conn.close()
    assert run("SELECT COUNT(*) FROM ledger_entries WHERE reason = 'x'") == [(0,)]


def test_the_writer_cannot_choose_the_time_of_a_row(db):
    """PostgreSQL stores dates Python cannot read, and then nothing could read that row back."""
    name, run = db
    _open(name).close()
    conn = _writer(name)
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        conn.cursor().execute("INSERT INTO ledger_entries (timestamp, reason, previous_hash, current_hash) "
                              "VALUES ('20000-01-01', 'x', 'y', 'z')")
    conn.close()


def test_a_database_that_still_lets_the_writer_choose_is_refused_until_provisioned(db):
    """What the version before this one left behind."""
    name, run = db
    run("GRANT INSERT ON ledger_entries TO ledger_reader")
    with pytest.raises(RuntimeError, match="may choose the number of a row"):
        _open(name)
    _open(name, read_only=True).close()  # an audit still runs
    done, record = _bootstrap(name)
    assert done.returncode == 0
    assert record["removed"] == ["grant INSERT on ledger_entries to ledger_reader"]
    ledger = _open(name)
    assert _append(ledger) and ledger.verify_chain()["ok"]
    ledger.close()


@pytest.mark.parametrize("right", SERVER_ROLES)
def test_an_account_that_reaches_the_server_itself_is_refused(db, role, right):
    name, run = db
    run(f"GRANT {right} TO {role}")
    with pytest.raises(RuntimeError, match=rf"a member of {right}, which is able to reach the server"):
        _open(name, runtime_user=role, runtime_password="pw")


def test_an_account_that_can_copy_the_server_is_refused(db, role):
    name, run = db
    run(f"ALTER ROLE {role} REPLICATION")
    with pytest.raises(RuntimeError, match="REPLICATION"):
        _open(name, runtime_user=role, runtime_password="pw")


# --- an older server's default: everyone may create in the schema -------------

_PLANT = ("CREATE FUNCTION public.planted(varchar, varchar) RETURNS bool LANGUAGE plpgsql AS $$ BEGIN "
          "IF (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN "
          "RAISE EXCEPTION 'planted code ran as the owner'; END IF; "
          "RETURN $1::text OPERATOR(pg_catalog.=) $2::text; END $$; "
          "CREATE OPERATOR public.= (LEFTARG = varchar, RIGHTARG = varchar, FUNCTION = public.planted)")
_OWNER_QUERY = "SELECT 1 FROM ledger_entries WHERE record_kind = 'observed_event'"


def test_a_schema_open_to_everyone_stops_the_writer_and_bootstrap_closes_it(db):
    name, run = db
    run("GRANT CREATE ON SCHEMA public TO PUBLIC")
    with pytest.raises(RuntimeError, match="create objects in the schema"):
        _open(name)
    done, record = _bootstrap(name)
    assert done.returncode == 0
    assert record["removed"] == ["grant CREATE on schema public to everyone"]
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        _writer(name).cursor().execute(_PLANT)
    _open(name).close()


def test_bootstrap_refuses_to_run_over_code_the_writer_planted(db):
    """What the closed schema prevents: the planted operator runs with the
    rights of whoever next queries the ledger, here the owner."""
    name, run = db
    _open(name).close()
    run("GRANT CREATE ON SCHEMA public TO PUBLIC")
    _writer(name).cursor().execute(_PLANT)
    with pytest.raises(psycopg2.errors.RaiseException, match="planted code ran as the owner"):
        run(_OWNER_QUERY)
    done, record = _bootstrap(name)
    assert done.returncode == 1 and record["result"] == "refused"
    assert "owner of 2 object(s)" in record["reason"]


# --- the bootstrap ------------------------------------------------------------

def test_a_second_bootstrap_changes_nothing_and_leaves_the_rows_alone(db):
    name, run = db
    ledger = _open(name)
    assert _append(ledger)
    rows = run("SELECT * FROM ledger_entries ORDER BY id")
    for _ in range(2):
        done, record = _bootstrap(name)
        assert done.returncode == 0
        assert (record["added"], record["removed"]) == ([], [])
    assert _append(ledger)  # a writer that was running keeps running
    assert ledger.verify_chain()["ok"]
    ledger.close()
    assert run("SELECT * FROM ledger_entries ORDER BY id")[:len(rows)] == rows


def test_bootstrap_refuses_an_altered_lock_instead_of_hiding_it(db):
    name, run = db
    run("ALTER TABLE ledger_entries DISABLE TRIGGER prevent_ledger_update")
    done, record = _bootstrap(name)
    assert done.returncode == 1 and "prevent_ledger_update is switched off" in record["reason"]
    assert run("SELECT tgenabled::text FROM pg_trigger WHERE tgname = 'prevent_ledger_update'") == [("D",)]


@pytest.mark.parametrize("unset", ["POSTGRES_PASSWORD", "ICEBERG_LEDGER_RUNTIME_USER",
                                   "ICEBERG_LEDGER_RUNTIME_PASSWORD"])
def test_bootstrap_with_a_setting_missing_touches_nothing(empty, unset):
    name, run = empty
    done, _ = _bootstrap(name, **{unset: None})
    assert done.returncode == 2 and f"{unset} is not set" in done.stderr
    assert run("SELECT to_regclass('public.ledger_entries')") == [(None,)]


def test_bootstrap_refuses_the_owner_as_the_runtime_account(empty):
    """It used to give the owner account the runtime password first, and only
    then refuse it as privileged."""
    name, run = empty
    secret = "SELECT rolpassword FROM pg_authid WHERE rolname = current_user"
    before = run(secret)
    done, record = _bootstrap(name, ICEBERG_LEDGER_RUNTIME_USER=PG_CONFIG["user"])
    assert done.returncode == 1 and "is the owner account" in record["reason"]
    assert run(secret) == before


def test_bootstrap_gives_no_password_to_a_privileged_account(db, role):
    name, run = db
    run(f"ALTER ROLE {role} CREATEROLE")
    done, record = _bootstrap(name, ICEBERG_LEDGER_RUNTIME_USER=role, ICEBERG_LEDGER_RUNTIME_PASSWORD="new")
    assert done.returncode == 1 and "CREATEROLE" in record["reason"]
    _connect(name, user=role, password="pw").close()  # the old password still holds


@pytest.mark.parametrize("right", ["SUPERUSER", "CREATEROLE", "REPLICATION"])
def test_a_first_bootstrap_gives_no_password_to_a_privileged_account(empty, right):
    """There is no ledger table yet, so nothing about the table can answer for it."""
    name, run = empty
    other = f"dba_{uuid.uuid4().hex[:8]}"
    run(f"CREATE ROLE {other} LOGIN {right} PASSWORD 'orig'")
    try:
        done, record = _bootstrap(name, ICEBERG_LEDGER_RUNTIME_USER=other,
                                  ICEBERG_LEDGER_RUNTIME_PASSWORD="new")
        assert done.returncode == 1 and "Refusing to start" in record["reason"]
        _connect(name, user=other, password="orig").close()
    finally:
        run(f"DROP ROLE {other}")


@pytest.mark.parametrize("grant, undo, found", [
    ("ALTER DATABASE {db} OWNER TO {role}", "ALTER DATABASE {db} OWNER TO CURRENT_USER",
     "owner of the database"),
    ("GRANT CREATE ON DATABASE {db} TO {role}", "REVOKE CREATE ON DATABASE {db} FROM {role}",
     "create schemas in the database"),
])
def test_rights_over_the_whole_database_are_refused(db, role, grant, undo, found):
    name, run = db
    names = {"db": f'"{name}"', "role": role}
    run(grant.format(**names))
    try:
        with pytest.raises(RuntimeError, match=found):
            _open(name, runtime_user=role, runtime_password="pw")
        done, record = _bootstrap(name, ICEBERG_LEDGER_RUNTIME_USER=role,
                                  ICEBERG_LEDGER_RUNTIME_PASSWORD="new")
        assert done.returncode == 1 and found in record["reason"]
    finally:
        run(undo.format(**names))


def test_an_audit_still_runs_on_an_older_or_open_ledger(db):
    """What only a writer needs does not stop an audit; an open schema is its finding."""
    name, run = db
    run("DROP INDEX idx_unique_observed_event_id")
    audit = _open(name, read_only=True, append_policy_marker=False)
    assert audit.verify_chain()["ok"]
    run("GRANT CREATE ON SCHEMA public TO PUBLIC")
    found = audit.verify_chain(mode="report")["violations"]
    audit.close()
    assert len(found) == 1 and "UNLOCKED" in found[0] and "create objects" in found[0]
    with pytest.raises(RuntimeError, match="create objects"):
        _open(name)


@pytest.mark.parametrize("key", ["KEY", "KEY_FILE", "KEYS_PREVIOUS", "KEYS_RETIRED_FILE"])
def test_production_bootstrap_refuses_to_hold_a_signing_key(empty, key):
    name, _ = empty
    done, _ = _bootstrap(name, FORTRESS_ENV="production",
                         **{"ICEBERG_LEDGER_ATTESTATION_KEY": None,
                            f"ICEBERG_LEDGER_ATTESTATION_{key}": "k" * 64})
    assert done.returncode == 2 and "never share a process" in done.stderr
    done, _ = _bootstrap(name, FORTRESS_ENV="production", ICEBERG_LEDGER_ATTESTATION_KEY=None)
    assert done.returncode == 0, done.stdout + done.stderr


def test_bootstrap_refuses_one_password_for_both_accounts(empty):
    done, record = _bootstrap(empty[0], ICEBERG_LEDGER_RUNTIME_PASSWORD=PG_CONFIG["password"])
    assert done.returncode == 1 and "is the owner password" in record["reason"]


def test_bootstrap_names_what_an_earlier_intruder_may_have_left(db):
    """The older writer held the owner login. What it planted outlives the upgrade."""
    name, run = db
    extra = f"planted_{uuid.uuid4().hex[:8]}"
    run("CREATE FUNCTION public.planted() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER "
        "AS 'BEGIN RETURN NEW; END'")
    run("CREATE TRIGGER planted BEFORE INSERT ON ledger_entries FOR EACH ROW EXECUTE FUNCTION planted()")
    run(f"CREATE ROLE {extra} LOGIN SUPERUSER")
    try:
        _, record = _bootstrap(name)
    finally:
        run(f"DROP ROLE {extra}")
    assert {f"account {extra} can act as a superuser", "trigger planted on ledger_entries",
            "function public.planted() runs with its owner's rights"} <= set(record["review"])


def test_bootstrap_prints_no_password(db):
    done, _ = _bootstrap(db[0], ICEBERG_LEDGER_RUNTIME_PASSWORD=os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"])
    assert os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"] not in done.stdout + done.stderr


# --- the shipped compose file (run for real by scripts/check_compose_boundary.sh) ---

with open(os.path.join(_APP, "docker-compose.yml"), encoding="utf-8") as _compose:
    _SERVICES = yaml.safe_load(_compose)["services"]


def test_only_the_database_and_the_bootstrap_get_the_owner_login():
    owner = ("POSTGRES_USER", "POSTGRES_PASSWORD", "${POSTGRES_PASSWORD")
    holders = {name for name, service in _SERVICES.items()
               if any(mark in f"{key}={value}" for mark in owner
                      for key, value in service.get("environment", {}).items())}
    assert holders == {"ledger", "ledger-bootstrap"}
    assert not any("env_file" in service for service in _SERVICES.values())


def test_the_bootstrap_service_is_not_a_standing_one():
    boot = _SERVICES["ledger-bootstrap"]
    assert boot["profiles"] == ["bootstrap"] and boot["restart"] == "no"
    assert not any("ledger-bootstrap" in service.get("depends_on", {}) for service in _SERVICES.values())


def test_no_service_holds_the_owner_login_and_the_signing_side():
    boot = _SERVICES["ledger-bootstrap"]
    assert not any("ATTESTATION" in key or "ANCHOR" in key for key in boot["environment"])
    assert "volumes" not in boot


def test_the_secrets_file_stays_out_of_the_image():
    """`docker compose` reads sentinel_os/.env, which sits in the build context."""
    with open(os.path.join(_APP, ".dockerignore"), encoding="utf-8") as listed:
        assert ".env" in listed.read().split("\n")


@pytest.mark.parametrize("lock", ["ledger_entries", "ledger_anchor_boot"])
def test_a_start_behind_a_lock_nobody_lets_go_of_says_so_and_stops(db, monkeypatch, lock):
    """EXECUTED before this check: with the writer's own login holding the append lock, a start waited for ever."""
    from governance import ledger_postgres
    monkeypatch.setattr(ledger_postgres, "BOOT_LOCK_WAIT_S", 0.3)
    holder = _writer(db[0])
    cur = holder.cursor()
    cur.execute("SELECT pg_advisory_lock(hashtext(%s)), pg_backend_pid()", (lock,))
    pid = cur.fetchone()[1]
    with pytest.raises(RuntimeError, match=f"Refusing to start. Held by database process {pid}"):
        _open(db[0])
    holder.close()
    _open(db[0]).close()


# --- operators and readers ----------------------------------------------------

def test_the_operator_commands_need_no_owner_login(db, tmp_path):
    name, run = db
    _open(name).close()
    for argv in (["verify_ledger.py"], ["record_floor_policy.py", "--floor", "lens", "--show"],
                 ["record_reviewer_revocation.py", "--lens", "regulatory:c/n:1", "--show"],
                 ["export_ledger.py", "--out", str(tmp_path / "export.json")]):
        done = subprocess.run([sys.executable, f"scripts/{argv[0]}", *argv[1:]], cwd=_APP,
                              env=_env(POSTGRES_DB=name), capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, (argv, done.stdout, done.stderr)
    assert len(json.loads((tmp_path / "export.json").read_text())["rows"]) == 2


def test_an_audit_changes_nothing_in_the_database(db):
    """It used to migrate the schema and re-apply a missing lock on its way in."""
    name, run = db
    run("DROP TRIGGER prevent_ledger_update ON ledger_entries")
    done = subprocess.run([sys.executable, "scripts/verify_ledger.py"], cwd=_APP,
                          env=_env(POSTGRES_DB=name), capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and "prevent_ledger_update is missing" in done.stdout
    assert run("SELECT COUNT(*) FROM pg_trigger WHERE tgname = 'prevent_ledger_update'") == [(0,)]


def test_the_twin_shipper_never_takes_the_owner_login(db, monkeypatch):
    import twin_shipper
    monkeypatch.setenv("POSTGRES_HOST", str(PG_CONFIG["host"]))
    monkeypatch.setenv("POSTGRES_DB", db[0])
    monkeypatch.setenv("POSTGRES_USER", PG_CONFIG["user"])
    monkeypatch.setenv("POSTGRES_PASSWORD", PG_CONFIG["password"])
    monkeypatch.setenv("ICEBERG_LEDGER_READONLY_PASSWORD", "ro-pw")
    assert _bootstrap(db[0])[0].returncode == 0
    conn = twin_shipper._ledger_conn()
    cur = conn.cursor()
    cur.execute("SELECT current_user, COUNT(*) FROM ledger_entries")
    assert cur.fetchone()[0] == "ledger_readonly"
    conn.close()
