"""A production ledger needs a head anchor.

verify_chain reports an emptied ledger as TRUNCATED only when the anchor file
at ICEBERG_LEDGER_ANCHOR_PATH exists. With no anchor configured an empty
ledger verifies OK, so a full wipe goes unseen. Under FORTRESS_ENV=production
(exactly that value, the repo's production switch) the ledger refuses to
start without an anchor path, before it opens a database connection. Outside
production nothing changes.
"""
import os

import psycopg2
import pytest

from governance.ledger_postgres import PostgreSQLLedger
from twin_custody import HEAD_ANCHOR_ENV, read_head_anchor

_PG = dict(host="localhost", port=5432, dbname="iceberg",
           user="iceberg", password="iceberg")
# Nothing listens on port 1: reaching the refusal there proves it comes
# before the ledger touches a database.
_NO_DATABASE = dict(_PG, host="127.0.0.1", port=1)


def _drop():
    conn = psycopg2.connect(connect_timeout=2, **_PG)
    conn.autocommit = True
    conn.cursor().execute("DROP TABLE IF EXISTS ledger_entries CASCADE;")
    conn.close()


def _provisioned():
    """An empty ledger set up by the separate owner step: a production writer
    is refused the owner login."""
    _drop()
    PostgreSQLLedger.provision(**_PG, runtime_user=os.environ["ICEBERG_LEDGER_RUNTIME_USER"],
                               runtime_password=os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"])


def _fresh_ledger(**overrides):
    _drop()
    return PostgreSQLLedger(**dict(_PG, **overrides))


@pytest.fixture(autouse=True)
def _restore_anchor_env():
    """Tests later in the run read whatever the primary ledger holds; leave
    the anchor variable as it was found."""
    before = os.environ.get(HEAD_ANCHOR_ENV)
    yield
    if before is None:
        os.environ.pop(HEAD_ANCHOR_ENV, None)
    else:
        os.environ[HEAD_ANCHOR_ENV] = before


@pytest.mark.parametrize("anchor_value", [None, ""])
def test_production_without_an_anchor_refuses_to_start(monkeypatch, anchor_value):
    monkeypatch.setenv("FORTRESS_ENV", "production")
    if anchor_value is None:
        monkeypatch.delenv(HEAD_ANCHOR_ENV, raising=False)
    else:
        monkeypatch.setenv(HEAD_ANCHOR_ENV, anchor_value)
    with pytest.raises(RuntimeError, match=r"^Security Exception: .*ICEBERG_LEDGER_ANCHOR_PATH"):
        PostgreSQLLedger(**_NO_DATABASE)


def test_production_with_an_anchor_starts_and_anchors_its_head(tmp_path, monkeypatch, signs_through_signet):
    path = tmp_path / "ledger.anchor"
    _provisioned()
    monkeypatch.setenv("FORTRESS_ENV", "production")
    monkeypatch.setenv(HEAD_ANCHOR_ENV, str(path))
    signs_through_signet()
    # A production profile refuses the dev override the suite's conftest sets.
    monkeypatch.delenv("ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE", raising=False)
    ledger = PostgreSQLLedger(host=_PG["host"], port=_PG["port"], dbname=_PG["dbname"])
    try:
        assert ledger.append("threshold_adjust", "billing_queue", 0.5, 0.6,
                             "production anchor test", {"why": "anchor"})
        anchor = read_head_anchor(str(path))
        result = ledger.verify_chain()
        assert result["ok"], result
        assert anchor["entries"] == result["entries"]
    finally:
        ledger.close()


@pytest.mark.parametrize("environment_name", [None, "staging"])
def test_outside_production_an_unanchored_ledger_still_starts(monkeypatch, environment_name):
    if environment_name is None:
        monkeypatch.delenv("FORTRESS_ENV", raising=False)
    else:
        monkeypatch.setenv("FORTRESS_ENV", environment_name)
    monkeypatch.delenv(HEAD_ANCHOR_ENV, raising=False)
    ledger = _fresh_ledger()
    try:
        assert ledger.append("threshold_adjust", "billing_queue", 0.5, 0.6,
                             "unanchored test", {"why": "no anchor"})
        assert ledger.verify_chain()["ok"]
    finally:
        ledger.close()
