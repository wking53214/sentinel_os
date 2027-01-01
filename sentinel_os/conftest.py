"""Repo-root pytest configuration.

governance/ledger_postgres.py's PostgreSQLLedger now refuses to boot
unless ICEBERG_LEDGER_RUNTIME_USER is set to a non-owner, non-superuser
role (see the ICEBERG_LEDGER_RUNTIME_USER fail-closed fix). Most tests
in this repo aren't testing THAT behavior specifically -- they just
want a working ledger -- so this gives every test a real, working,
already-restricted default identity (the `ledger_reader` role the
ledger itself creates via ledger_immutability.sql) instead of making
every test file hand-roll credentials.

Tests that want a different runtime identity on purpose (e.g.
test_production_harness_breakers.py's `harness_no_claude` fixture,
which needs a role it can surgically revoke INSERT from) set their own
env vars for the duration of that test and are unaffected -- this
fixture only fills in a default when the var is unset or empty, never
overrides an explicit value.
"""
import os
import pytest

_PG_OWNER = dict(host="localhost", port=5432, dbname="iceberg",
                  user="iceberg", password="iceberg")

# authorized_by attestation is enforced by default (TACK Layer 5, step 2.7)
# and a ledger refuses to start without a signing key. The suite runs in
# that real configuration: unless a run configures its own key or the
# dev-only override, every test ledger signs with this test-only key. It is
# fixture material, like ledger_reader_test_pw above, never a default the
# ledger itself would accept -- authorized_by_attestation has no fallback.
_TEST_ATTESTATION_KEY = "sentinel-os-test-suite-attestation-key-not-a-secret"
if not (os.environ.get("ICEBERG_LEDGER_ATTESTATION_KEY")
        or os.environ.get("ICEBERG_LEDGER_ATTESTATION_KEY_FILE")
        or os.environ.get("ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE")):
    os.environ["ICEBERG_LEDGER_ATTESTATION_KEY"] = _TEST_ATTESTATION_KEY
# The ledger refuses a governance decision that arrives without the episode
# it was judged from, because the conservation boundary needs the episode and
# the ledger is the point of durability. Most tests in this suite test the
# ledger itself (chain, receipts, attestation) and append hand-built records
# with no episode, so the suite runs with the dev-only override on. A decision
# that DOES arrive with an episode is verified regardless of the override, and
# the tests that prove enforcement (test_ledger_conservation_boundary.py)
# switch the override off for themselves.
os.environ.setdefault("ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE", "1")
_LEDGER_READER_TEST_PASSWORD = "ledger_reader_test_pw"


def _pg_available() -> bool:
    try:
        import psycopg2
        conn = psycopg2.connect(connect_timeout=2, **_PG_OWNER)
        conn.close()
        return True
    except Exception:
        return False


@pytest.fixture(scope="session", autouse=True)
def _ensure_default_ledger_runtime_role():
    """Once per session: make sure `ledger_reader` has a known password,
    and that sentinelsvc (if the twin live-suite's OS identity exists)
    is a member of `ledger_readonly`, the account the twin shipper reads as.

    The role itself is created idempotently by ledger_immutability.sql
    (which every PostgreSQLLedger construction applies), but CREATE ROLE
    there deliberately doesn't set a password inline (no credential
    baked into a file that gets committed). Tests need one set up front
    so the very first ledger construction of the session -- which now
    must resolve a working non-owner runtime user before it can even
    open its pool -- doesn't fail on auth before it gets anywhere near
    the code being tested.

    The sentinelsvc grant lives HERE rather than only in
    scripts/twin_ensure_services.sh because this fixture is the one
    place guaranteed to run before ledger_reader is first needed,
    regardless of collection order -- twin_ensure_services.sh grants
    membership too (for a bare `twin_ensure_services` run outside
    pytest), but if test_twin_live.py's own session-scoped `services`
    fixture happened to run before this one in a given collection
    order, that script would find no ledger role yet to grant into and
    silently skip, leaving twin_shipper.py unable to read the ledger for
    the rest of that session. Doing it here removes the ordering
    dependency: by the time ANY test in the session needs them, both
    roles and (when applicable) sentinelsvc's membership already exist.
    """
    if not _pg_available():
        yield
        return
    import psycopg2
    conn = psycopg2.connect(connect_timeout=2, **_PG_OWNER)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute(
        "DO $$ BEGIN "
        "IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='ledger_reader') THEN "
        "CREATE ROLE ledger_reader WITH LOGIN PASSWORD %(pw)s; "
        "ELSE ALTER ROLE ledger_reader WITH PASSWORD %(pw)s; "
        "END IF; END $$;",
        {"pw": _LEDGER_READER_TEST_PASSWORD},
    )
    cur.execute(
        "DO $$ BEGIN "
        "IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='ledger_readonly') THEN "
        "CREATE ROLE ledger_readonly WITH LOGIN; "
        "END IF; "
        "IF EXISTS (SELECT FROM pg_roles WHERE rolname='sentinelsvc') THEN "
        "REVOKE ledger_reader FROM sentinelsvc; "
        "GRANT ledger_readonly TO sentinelsvc; "
        "END IF; END $$;"
    )
    conn.close()
    yield


@pytest.fixture(autouse=True)
def _default_ledger_runtime_user(_ensure_default_ledger_runtime_role):
    """Before every test: fill in a working runtime identity if the test
    (or a stale module-level default) left the var unset or empty.

    Checked with .get() + falsy test rather than setdefault(), because
    a couple of test files do
    `os.environ.setdefault("ICEBERG_LEDGER_RUNTIME_USER", "")` at import
    time -- a leftover from when an empty string meant "fall back to
    the owner credentials". That value is present-but-empty, so a plain
    setdefault() here would never override it. Falsy-check does.
    """
    if not os.environ.get("ICEBERG_LEDGER_RUNTIME_USER"):
        os.environ["ICEBERG_LEDGER_RUNTIME_USER"] = "ledger_reader"
    if not os.environ.get("ICEBERG_LEDGER_RUNTIME_PASSWORD"):
        os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"] = _LEDGER_READER_TEST_PASSWORD
    yield


# ---------------------------------------------------------------------------
# No unreviewed skipped tests. Enforced, not asked for. Modelled on CNS's
# conftest.py.
#
# A skipped test reports success and verifies nothing, and it stops failing
# when the thing it skipped for goes away. The 22 BISG tests skipped in every
# CI run for that reason, with CI green. So any test that declines to run
# fails the session: pytest.skip(), @pytest.mark.skip, @pytest.mark.skipif,
# pytest.importorskip, and XPASS (a marker that outlived its premise). XFAIL is
# listed but not fatal: it ran, and it failed as declared.
#
# The one exception is SKIP_ALLOWLIST below: each entry names one test and the
# exact skip reason it may give, with why CI cannot run it. A listed test that
# skips for any other reason still fails the run. There is no pattern or
# file-wide entry. Add an entry only in a reviewed change that says why.
#
# The guard is registered as a plugin in pytest_configure, not as conftest
# hooks, so it also sees ../tools, which is outside this conftest's
# directory. Tests/test_skip_guard.py proves it fails a run on a skip.
# ---------------------------------------------------------------------------

_LIVE_CENSUS_REASON = "CENSUS_API_KEY not set, or Census geocoding/ACS services unreachable"
_LIVE_CENSUS_WHY = (
    "needs CENSUS_API_KEY and outbound access to the Census geocoder and ACS; "
    "CI has neither. Runs in the BISG step if both are provided."
)

# "file.py::test" (matched after any directory prefix, which depends on the
# rootdir) -> (text the skip reason must contain, why CI cannot run it)
SKIP_ALLOWLIST = {
    "test_bisg_estimator_live.py::test_geocoder_resolves_a_real_address_to_a_real_tract":
        (_LIVE_CENSUS_REASON, _LIVE_CENSUS_WHY),
    "test_bisg_estimator_live.py::test_geocoder_returns_none_for_a_nonsense_address":
        (_LIVE_CENSUS_REASON, _LIVE_CENSUS_WHY),
    "test_bisg_estimator_live.py::test_acs_national_totals_are_real_and_plausible":
        (_LIVE_CENSUS_REASON, _LIVE_CENSUS_WHY),
    "test_bisg_estimator_live.py::test_full_estimate_for_a_hispanic_associated_surname_skews_hispanic":
        (_LIVE_CENSUS_REASON, _LIVE_CENSUS_WHY),
    "test_bisg_estimator_live.py::test_full_estimate_missing_surname_or_address_is_indeterminate":
        (_LIVE_CENSUS_REASON, _LIVE_CENSUS_WHY),
    "test_bisg_estimator_live.py::test_full_estimate_unresolvable_address_is_indeterminate_not_fabricated":
        (_LIVE_CENSUS_REASON, _LIVE_CENSUS_WHY),
}


def _allowlisted(nodeid, reason):
    for suffix, (expected_reason, _why) in SKIP_ALLOWLIST.items():
        if (nodeid == suffix or nodeid.endswith("/" + suffix)) and expected_reason in reason:
            return True
    return False


class _SkipGuard:
    def __init__(self):
        self.declined = []
        self.allowed = []
        self.xfailed = []

    def pytest_runtest_logreport(self, report):
        if report.skipped:
            if hasattr(report, "wasxfail"):
                self.xfailed.append((report.nodeid, str(report.wasxfail or "")))
                return
            # report.longrepr is (path, lineno, "Skipped: reason") for a skip.
            if isinstance(report.longrepr, tuple) and len(report.longrepr) == 3:
                reason = str(report.longrepr[2])
            else:
                reason = str(report.longrepr or "")
            if _allowlisted(report.nodeid, reason):
                self.allowed.append((report.nodeid, reason))
            else:
                self.declined.append(("SKIP", report.nodeid, reason))
        elif report.when == "call" and report.passed and hasattr(report, "wasxfail"):
            self.declined.append((
                "XPASS", report.nodeid,
                "marked expected-to-fail but passed: the marker outlived its premise",
            ))

    def pytest_terminal_summary(self, terminalreporter):
        w = terminalreporter
        if self.allowed:
            w.section("skips on the reviewed allowlist (not fatal)", sep="-",
                      yellow=True)
            for nodeid, reason in self.allowed:
                w.line(f"  SKIP  {nodeid}")
                w.line(f"        {reason.strip()[:220]}")
        if self.xfailed:
            w.section("known failures carried by this suite (not fatal)", sep="-",
                      yellow=True)
            for nodeid, reason in self.xfailed:
                w.line(f"  XFAIL  {nodeid}")
                if reason:
                    w.line(f"         {reason.strip()[:200]}")
        if not self.declined:
            return
        w.section("tests that declined to run", sep="=", red=True, bold=True)
        for kind, nodeid, reason in self.declined:
            w.line(f"  {kind}  {nodeid}")
            if reason:
                w.line(f"        {reason.strip()[:220]}")
        w.line("")
        w.line("A skipped test reports success and verifies nothing, and stops")
        w.line("failing when the thing it skipped for goes away. Assert the gap")
        w.line("instead, or add a reviewed SKIP_ALLOWLIST entry in conftest.py.")

    def pytest_sessionfinish(self, session, exitstatus):
        """Fail the run. Without this the suite reports green and CI believes it."""
        if self.declined and exitstatus == 0:
            session.exitstatus = 1


def pytest_configure(config):
    if not config.pluginmanager.has_plugin("sentinel_skip_guard"):
        config.pluginmanager.register(_SkipGuard(), "sentinel_skip_guard")
