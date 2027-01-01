import sys
import os
import secrets
from contextlib import contextmanager

import pytest

# Normalize working directory to sentinel_os/ for all tests.
# Tests that reference relative paths (e.g., 'api_server_resilient.py',
# './certs/cert.pem') expect to run from the code root. pytest runs
# from the repo root (one level up), so tests would fail without this.
@pytest.fixture(autouse=True)
def ensure_test_cwd():
    """Ensure tests run from the sentinel_os/ directory."""
    code_root = os.path.dirname(os.path.dirname(__file__))
    old_cwd = os.getcwd()
    os.chdir(code_root)
    yield
    os.chdir(old_cwd)


# Add parent directory to path so tests can import modules
parent = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, parent)

# Operator secret for the twin register route (fail-closed when unset).
# Generated per run, so no key is hard-coded in the suite.
os.environ.setdefault("TWIN_RECEIVER_REGISTRATION_SECRET", secrets.token_hex(32))


def pytest_pyfunc_call(pyfuncitem):
    """Make a returned False binding instead of silently ignored.

    Several suites in this repo signal failure by returning False (a
    habit from their __main__ runners). Bare pytest ignores return
    values, so a test could print a failure banner and return False
    while pytest counted it as PASSED -- test_ledger_recovery did
    exactly that at baseline. This hook runs the test itself and fails
    it when it returns False.
    """
    testfunction = pyfuncitem.obj
    funcargs = {
        arg: pyfuncitem.funcargs[arg]
        for arg in pyfuncitem._fixtureinfo.argnames
    }
    result = testfunction(**funcargs)
    if result is False:
        pytest.fail(
            f"{pyfuncitem.name} returned False "
            f"(test signaled failure via its return value)"
        )
    return True




PG_CONFIG = dict(host="localhost", port=5432, dbname="iceberg",
                  user="iceberg", password="iceberg")


def _pg_available() -> bool:
    try:
        import psycopg2
        conn = psycopg2.connect(connect_timeout=2, **PG_CONFIG)
        conn.close()
        return True
    except Exception:
        return False


@pytest.fixture
def test_ledger():
    """Real PostgreSQLLedger against a live database, fresh table per test.

    Skips only if PostgreSQL is genuinely unreachable at
    iceberg/iceberg@localhost:5432 -- this used to skip unconditionally
    regardless of whether a database was available, which meant these
    tests could never actually run even in an environment with Postgres
    configured. Now it probes first, same pattern as the
    requires_pg / _pg_available check in
    test_cassette_governs_every_decision.py.
    """
    if not _pg_available():
        pytest.skip("Ledger tests require PostgreSQL (iceberg/iceberg@localhost:5432)")

    import psycopg2
    from governance.ledger_postgres import PostgreSQLLedger

    conn = psycopg2.connect(connect_timeout=2, **PG_CONFIG)
    conn.autocommit = True
    conn.cursor().execute("DROP TABLE IF EXISTS ledger_entries CASCADE;")
    conn.close()

    ledger = PostgreSQLLedger(**PG_CONFIG)

    # The DROP TABLE above wipes any immutability triggers/grants along with
    # the table (they're attached to the table, not the schema). Reapply
    # them so the fixture doesn't silently leave H-A's protections undone
    # for whatever uses this database next.
    immutability_sql_path = os.path.join(parent, "ledger_immutability.sql")
    if os.path.exists(immutability_sql_path):
        conn = psycopg2.connect(connect_timeout=2, **PG_CONFIG)
        conn.autocommit = True
        with open(immutability_sql_path) as f:
            conn.cursor().execute(f.read())
        conn.close()

    yield ledger
    ledger.close()


@pytest.fixture
def test_cassette():
    """Real governing cassette (the default IVR cassette).

    Previously skipped unconditionally with no attempt to construct one;
    the default IvrCassette is what the rest of the codebase treats as
    "a cassette" (see cassette_loader.CassetteLoader / production_harness),
    so it's a faithful stand-in here.
    """
    from cassettes.ivr_cassette import IvrCassette
    return IvrCassette()


@pytest.fixture
def signs_through_signet(tmp_path, monkeypatch):
    """A running SIGNET, and this process set up to sign through it as production demands. Call it to take the shared
    key away: a test can first write with that key, as a ledger from before SIGNET was written."""
    from Tests.test_signet_connection import _Apart, _use  # lazy: it imports this file
    from governance import signet_attestation as sa
    box = _Apart(tmp_path / "production-signet").start()

    def switch():
        _use(monkeypatch, box)
        monkeypatch.setenv(sa.ENV_MIN_VERSION, "1")
        # Production wants SIGNET under another account, and a test has only one. check_compose_boundary.sh has two.
        monkeypatch.setattr(sa, "_own_account", lambda: box.uid + 1)
        return box
    yield switch
    box.stop()


@contextmanager
def before_the_link_check(run):
    """For a test about what the readers and checkers do with a row out of place. The database refuses one now
    (check_ledger_link); a ledger from before that, or its owner, may still hold one. `run` runs SQL as the owner."""
    run("ALTER TABLE ledger_entries DISABLE TRIGGER check_ledger_link")
    try:
        yield
    finally:
        run("ALTER TABLE ledger_entries ENABLE TRIGGER check_ledger_link")
