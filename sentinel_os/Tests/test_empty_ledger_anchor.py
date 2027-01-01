"""An emptied ledger does not verify as OK under its head anchor.

verify_chain used to return ok with 0 entries before it looked at the
external head anchor, so a table emptied after rows were anchored passed.
These tests need no database: verify_chain reads its rows through
self.pool, so a ledger built without __init__ and handed a pool that
returns no rows is the empty table. The live-database version of the same
case is test_e_an_emptied_ledger_is_truncated_under_its_anchor in
test_verdict_receipts.py.
"""

import json
import os
import subprocess
import sys

import pytest

from governance import authorized_by_attestation as att
from governance.ledger_postgres import PostgreSQLLedger
import twin_custody as tc

_KEY = b"empty-ledger-test-key-not-a-real-secret"
_OK_EMPTY = {"ok": True, "entries": 0, "violations": [], "unscreened": [],
             "unevidenced": [], "downgraded": [], "unobligated": [], "unlisted": []}

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TOOL = os.path.join(_REPO, "tools", "verify_receipts.py")


class _EmptyCursor:
    def execute(self, *args, **kwargs):
        return None

    def fetchall(self):
        return []


class _Conn:
    def cursor(self):
        return _EmptyCursor()


class _Pool:
    def getconn(self):
        return _Conn()

    def putconn(self, conn):
        return None


def _empty_ledger():
    ledger = object.__new__(PostgreSQLLedger)
    ledger.pool = _Pool()
    ledger._append_only_problems = lambda cursor: []  # no database to read the locks from
    return ledger


@pytest.fixture
def keyed(monkeypatch):
    for var in (att.ENV_KEY_FILE, att.ENV_DEV_OVERRIDE):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv(att.ENV_KEY, _KEY.decode())
    monkeypatch.setenv(att.ENV_REQUIRE, "1")


def test_empty_table_with_no_anchor_configured_is_unchanged(keyed, monkeypatch):
    monkeypatch.delenv(tc.HEAD_ANCHOR_ENV, raising=False)
    assert _empty_ledger().verify_chain() == _OK_EMPTY


def test_empty_table_with_an_anchor_location_but_no_anchor_yet_is_ok(keyed, monkeypatch, tmp_path):
    """A configured location with no file is a ledger never appended to."""
    monkeypatch.setenv(tc.HEAD_ANCHOR_ENV, str(tmp_path / "ledger.anchor"))
    assert _empty_ledger().verify_chain() == _OK_EMPTY


def test_emptied_table_under_an_anchor_that_sealed_rows_is_truncated(keyed, monkeypatch, tmp_path):
    path = tmp_path / "ledger.anchor"
    tc.write_head_anchor(str(path), "h" * 64, 3, _KEY)
    monkeypatch.setenv(tc.HEAD_ANCHOR_ENV, str(path))

    result = _empty_ledger().verify_chain(mode="audit")
    assert result["ok"] is False
    assert result["entries"] == 0
    assert result["violations"] == [
        "Chain: TRUNCATED (the chain holds 0 row(s) but the anchor sealed 3; "
        "3 row(s) are missing from the tail)"]

    with pytest.raises(Exception, match="TRUNCATED"):
        _empty_ledger().verify_chain()          # strict mode raises, as for any violation


def test_empty_table_under_an_anchor_that_sealed_nothing_is_ok(keyed, monkeypatch, tmp_path):
    """An anchor at the genesis head (0 entries) vouches for an empty chain."""
    path = tmp_path / "ledger.anchor"
    tc.write_head_anchor(str(path), "genesis", 0, _KEY)
    monkeypatch.setenv(tc.HEAD_ANCHOR_ENV, str(path))
    assert _empty_ledger().verify_chain() == _OK_EMPTY


def test_empty_table_under_an_unreadable_or_untrusted_anchor_is_truncated(keyed, monkeypatch, tmp_path):
    """Same as for a chain with rows: an anchor that cannot be read or
    trusted vouches for nothing, so it fails closed."""
    path = tmp_path / "ledger.anchor"
    path.write_text("not an anchor\n")
    monkeypatch.setenv(tc.HEAD_ANCHOR_ENV, str(path))
    result = _empty_ledger().verify_chain(mode="audit")
    assert result["ok"] is False
    assert [v.split(" (")[0] for v in result["violations"]] == ["Chain: TRUNCATED"]

    tc.write_head_anchor(str(path), "genesis", 0, b"some-other-key-not-held-here")
    result = _empty_ledger().verify_chain(mode="audit")
    assert result["ok"] is False
    assert "anchor cannot be trusted" in result["violations"][0]


def test_the_ledger_and_the_offline_verifier_agree_on_an_emptied_export(keyed, monkeypatch, tmp_path):
    """tools/verify_receipts.py already printed TRUNCATED for an empty
    export under the same anchor; verify_chain now reports the same detail."""
    anchor = tmp_path / "ledger.anchor"
    tc.write_head_anchor(str(anchor), "h" * 64, 3, _KEY)
    monkeypatch.setenv(tc.HEAD_ANCHOR_ENV, str(anchor))
    ledger_detail = _empty_ledger().verify_chain(mode="audit")["violations"][0]

    export = tmp_path / "export.json"
    export.write_text(json.dumps({"format": "sentinel_os.ledger_export.v1",
                                  "columns": list(tc.SHIPPED_COLUMNS), "rows": []}))
    key_file = tmp_path / "keys.txt"
    key_file.write_text(_KEY.decode() + "\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("ICEBERG_LEDGER_ATTESTATION")}
    run = subprocess.run(
        [sys.executable, TOOL, "--export", str(export), "--anchor", str(anchor),
         "--trusted-fingerprints", att.key_fingerprint(_KEY), "--key-file", str(key_file)],
        capture_output=True, text=True, env=env)
    assert run.returncode == 1, run.stdout + run.stderr
    first = run.stdout.splitlines()[0]
    assert first.startswith("TRUNCATED row=- ")
    tool_detail = first[len("TRUNCATED row=- "):]
    assert ledger_detail == f"Chain: TRUNCATED ({tool_detail})"
