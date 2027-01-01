"""test_ledger_link -- the database refuses a row that does not link to the newest one.

The attacker here holds the worker's database login and nothing else. Before the check, a row left
uncommitted put the honest row after it out of place for good, and writing stopped (EV-4).
"""
import os
import threading

import psycopg2
import pytest

import twin_custody as tc
from Tests.conftest import PG_CONFIG
from Tests.test_anchor_guard import world  # noqa: F401  (fixture)
from Tests.test_signed_decisions import _decide, _rows, harness  # noqa: F401  (fixture)
from governance.ledger_postgres import PostgreSQLLedger

COLUMNS = ("action_type", "node", "reason", "data", "previous_hash", "current_hash")


@pytest.fixture
def decided(harness):  # noqa: F811
    started = harness()
    _decide(started, "S-1")
    return started


@pytest.fixture
def attacker(world):  # noqa: F811
    conn = psycopg2.connect(**{**PG_CONFIG, "dbname": world[0].dbname,
                               "user": os.environ["ICEBERG_LEDGER_RUNTIME_USER"],
                               "password": os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"]})
    yield conn
    conn.close()


def _row(previous, **changed):
    row = {**dict.fromkeys(tc.SHIPPED_COLUMNS), "action_type": "x", "node": "n", "reason": "r", "data": {},
           "previous_hash": previous}
    return {**row, "current_hash": tc.recompute_current_hash(row), **changed}


def _insert(conn, *rows):
    one = "(%s, %s, %s, '{}', %s, %s)"
    conn.cursor().execute(f"INSERT INTO ledger_entries ({', '.join(COLUMNS)}) VALUES {', '.join([one] * len(rows))}",
                          [row[c] for row in rows for c in COLUMNS if c != "data"])


def _head(world):  # noqa: F811
    return _rows(world[1])[-1]["current_hash"]


def _still_writes(world, decided):  # noqa: F811
    _decide(decided, "S-after")
    assert decided.ledger.verify_chain(mode="audit")["violations"] == []


def test_a_row_left_open_no_longer_breaks_the_honest_row_after_it(world, decided, attacker):  # noqa: F811
    _insert(attacker, _row(_head(world)))
    failed = []

    def honest():
        try:
            _decide(decided, "S-2")
        except Exception as exc:
            failed.append(exc)
    writer = threading.Thread(target=honest)
    writer.start()
    writer.join(1)
    assert writer.is_alive()                # it waits for the open insert, and then links to it
    attacker.commit()
    writer.join(20)
    assert not writer.is_alive() and not failed
    _still_writes(world, decided)


@pytest.mark.parametrize("changed", [
    {"previous_hash": "f" * 64}, {"previous_hash": None}, {"previous_hash": "genesis"}, {"current_hash": None}])
def test_a_row_out_of_place_is_refused(world, decided, attacker, changed):  # noqa: F811
    with pytest.raises(psycopg2.errors.RaiseException, match="does not link"):
        _insert(attacker, _row(_head(world), **changed))
    attacker.rollback()
    _still_writes(world, decided)


def test_two_rows_in_one_statement_cannot_share_a_link(world, decided, attacker):  # noqa: F811
    head = _head(world)
    with pytest.raises(psycopg2.errors.RaiseException, match="does not link"):
        _insert(attacker, _row(head), _row(head, node="other"))
    attacker.rollback()
    _still_writes(world, decided)


@pytest.mark.parametrize("level", ["REPEATABLE READ", "SERIALIZABLE"])
def test_an_old_view_of_the_table_does_not_help(world, decided, attacker, level):  # noqa: F811
    cursor = attacker.cursor()
    cursor.execute(f"SET TRANSACTION ISOLATION LEVEL {level}")
    cursor.execute("SELECT count(*) FROM ledger_entries")
    old = _head(world)
    _decide(decided, "S-2")
    with pytest.raises(psycopg2.errors.RaiseException, match="read committed"):
        _insert(attacker, _row(old))
    attacker.rollback()
    _still_writes(world, decided)


def test_a_number_drawn_early_does_not_help(world, decided, attacker):  # noqa: F811
    """The row's number is drawn first and its link is worked out last, after an honest row took a later number."""
    attacker.cursor().execute("""
        CREATE FUNCTION pg_temp.late() RETURNS text LANGUAGE plpgsql VOLATILE AS $$
        DECLARE seen text; was text;
        BEGIN
            SELECT current_hash INTO was FROM public.ledger_entries ORDER BY id DESC LIMIT 1;
            FOR i IN 1..200 LOOP
                PERFORM pg_sleep(0.05);
                SELECT current_hash INTO seen FROM public.ledger_entries ORDER BY id DESC LIMIT 1;
                IF seen <> was THEN RETURN seen; END IF;
            END LOOP;
            RETURN was;
        END $$""")
    attacker.commit()
    caught = []

    def early():
        try:
            attacker.cursor().execute("INSERT INTO ledger_entries (action_type, previous_hash, current_hash) "
                                      "VALUES ('x', pg_temp.late(), repeat('a', 64))")
            attacker.commit()
        except psycopg2.Error as exc:
            attacker.rollback()
            caught.append(exc)
    thread = threading.Thread(target=early)
    thread.start()
    threading.Event().wait(0.5)
    _decide(decided, "S-2")
    thread.join(20)
    assert caught and "does not link" in str(caught[0])
    _still_writes(world, decided)


def test_a_table_of_the_same_name_does_not_fool_it(world, decided, attacker):  # noqa: F811
    cursor = attacker.cursor()
    cursor.execute("CREATE TEMP TABLE ledger_entries (id bigint, current_hash text)")
    cursor.execute(f"INSERT INTO pg_temp.ledger_entries VALUES (1, '{'f' * 64}')")
    with pytest.raises(psycopg2.errors.RaiseException, match="does not link"):
        cursor.execute("INSERT INTO public.ledger_entries (action_type, previous_hash, current_hash) "
                       "VALUES ('x', %s, %s)", ("f" * 64, "a" * 64))
    attacker.rollback()
    _still_writes(world, decided)


def test_the_worker_cannot_switch_it_off(world, decided, attacker):  # noqa: F811
    for attempt in ("ALTER TABLE ledger_entries DISABLE TRIGGER check_ledger_link",
                    "DROP TRIGGER check_ledger_link ON ledger_entries", "SET session_replication_role = replica",
                    "CREATE OR REPLACE FUNCTION public.check_ledger_link() RETURNS trigger LANGUAGE plpgsql AS "
                    "'BEGIN RETURN NEW; END'"):
        with pytest.raises(psycopg2.Error):
            attacker.cursor().execute(attempt)
        attacker.rollback()


def test_a_ledger_without_it_does_not_start(world, decided):  # noqa: F811
    world[1]("DROP TRIGGER check_ledger_link ON ledger_entries")
    with pytest.raises(RuntimeError, match="check_ledger_link is missing"):
        PostgreSQLLedger(host=PG_CONFIG["host"], port=PG_CONFIG["port"], dbname=world[0].dbname,
                         user=os.environ["ICEBERG_LEDGER_RUNTIME_USER"],
                         password=os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"])


def test_a_number_nobody_drew_does_not_stop_writing(world, decided, attacker):  # noqa: F811
    """One row with the highest number there is would leave no number for the honest row after it. The login may not
    state a number at all (ledger_immutability.sql grants it every column but that one)."""
    row = _row(_head(world))
    for number in (2 ** 63 - 1, _rows(world[1])[-1]["id"] + 50):
        with pytest.raises(psycopg2.errors.InsufficientPrivilege):
            attacker.cursor().execute("INSERT INTO ledger_entries (id, action_type, previous_hash, current_hash) "
                                      "VALUES (%s, 'x', %s, %s)", (number, row["previous_hash"], row["current_hash"]))
        attacker.rollback()
    _still_writes(world, decided)


@pytest.mark.parametrize("made", ["CREATE DOMAIN pg_temp.text AS name", 'CREATE DOMAIN pg_temp.text AS "char"'])
def test_a_type_of_the_same_name_does_not_fool_it(world, decided, attacker, made):  # noqa: F811
    """`name` keeps 63 characters, so a link cut short would match a newest hash cut short."""
    head = _head(world)
    attacker.cursor().execute(made)
    for short in (head[:63], head[:1]):
        with pytest.raises(psycopg2.errors.RaiseException, match="does not link"):
            _insert(attacker, _row(short))
        attacker.rollback()
        attacker.cursor().execute(made)
    attacker.rollback()
    _still_writes(world, decided)


def test_its_fixed_search_path_is_part_of_the_proof(world, decided):  # noqa: F811
    from governance.ledger_locks import lock_problems
    world[1]("ALTER FUNCTION check_ledger_link() RESET search_path")
    with psycopg2.connect(**{**PG_CONFIG, "dbname": world[0].dbname}) as conn:
        [problem] = lock_problems(conn.cursor())
    conn.close()
    assert "fixed search path" in problem


@pytest.mark.parametrize("setting, value", [
    ("default_transaction_isolation", "'repeatable read'"), ("extra_float_digits", "'-15'")])
def test_the_logins_own_defaults_do_not_stop_the_next_writer(world, decided, attacker, setting, value):  # noqa: F811
    """An account may change its own defaults, and they outlast the attacker's connection."""
    user = os.environ["ICEBERG_LEDGER_RUNTIME_USER"]
    attacker.cursor().execute(f"ALTER ROLE {user} SET {setting} = {value}")
    attacker.commit()
    try:
        ledger = PostgreSQLLedger(host=PG_CONFIG["host"], port=PG_CONFIG["port"], dbname=world[0].dbname, user=user,
                                  password=os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"])
        assert ledger.append("threshold_adjust", "n", 0.123456789, 0.2, "r", {})
        assert ledger.verify_chain(mode="audit")["violations"] == []
    finally:
        world[1](f"ALTER ROLE {user} RESET {setting}")
