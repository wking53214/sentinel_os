"""A write after tampering does not make the ledger verify again.

The head anchor is one file, rewritten after every append. It used to be
rewritten without a look at the old one, so after rows were removed or
rewritten in the database the next ordinary write sealed the damaged chain
and verify_chain went from TRUNCATED back to ok. Now an anchor the chain no
longer contains is left alone, and the writer stops.

Needs the live test database, like test_verdict_receipts.py, whose helpers
these tests use.
"""

import threading

import pytest

import twin_custody as tc
from governance import authorized_by_attestation as att
from governance.ledger_postgres import LedgerAnchorError, PostgreSQLLedger
from Tests.test_verdict_receipts import (_KEY, _OTHER_KEY, _PG, _anchored_ledger,
                                         _delete_last_rows, _rows)


def _write(ledger, n=1):
    for i in range(n):
        assert ledger.append("threshold_adjust", "billing_queue", 0.5, 0.6,
                             "a later write", {"n": i})


def _violations(ledger):
    return ledger.verify_chain(mode="audit")["violations"]


@pytest.mark.parametrize("removed,written_after", [
    (1, 1),   # as many rows as before, one of them different
    (3, 1),   # still shorter than the anchor sealed
    (3, 6),   # longer than it was: only the hash at the sealed row shows it
    (5, 1),   # emptied, then used again
])
def test_writing_on_after_rows_were_removed_does_not_clear_truncated(
        tmp_path, monkeypatch, removed, written_after):
    ledger, path = _anchored_ledger(tmp_path, monkeypatch)
    try:
        sealed = tc.read_head_anchor(path)
        assert sealed["entries"] == 5
        _delete_last_rows(removed)
        for _ in range(written_after):
            with pytest.raises(LedgerAnchorError):
                _write(ledger)
        assert len(_rows()) == 5 - removed + written_after, "the row itself is saved"
        assert tc.read_head_anchor(path) == sealed
        assert any("TRUNCATED" in v for v in _violations(ledger))
    finally:
        ledger.close()


def test_restarting_after_rows_were_removed_does_not_clear_truncated(tmp_path, monkeypatch):
    """Start-up can append a row of its own (the attestation marker): it is refused first."""
    ledger, path = _anchored_ledger(tmp_path, monkeypatch)
    ledger.close()
    sealed = tc.read_head_anchor(path)
    _delete_last_rows(5)
    with pytest.raises(LedgerAnchorError):
        PostgreSQLLedger(**_PG)
    ledger = PostgreSQLLedger(append_policy_marker=False, read_only=True, **_PG)
    try:
        assert len(_rows()) == 0
        assert tc.read_head_anchor(path) == sealed
        assert any("TRUNCATED" in v for v in _violations(ledger))
    finally:
        ledger.close()


def test_an_altered_or_unreadable_anchor_is_not_replaced(tmp_path, monkeypatch):
    ledger, path = _anchored_ledger(tmp_path, monkeypatch)
    try:
        forged = tc.build_head_anchor(_rows()[0]["current_hash"], 1, _OTHER_KEY)
        for text in (tc.json.dumps(forged), tc.json.dumps(dict(forged, entries="many")), "not an anchor"):
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
            with pytest.raises(LedgerAnchorError):
                _write(ledger)
            with open(path, encoding="utf-8") as fh:
                assert fh.read() == text
    finally:
        ledger.close()


def test_a_chain_that_only_grew_keeps_being_anchored(tmp_path, monkeypatch):
    ledger, path = _anchored_ledger(tmp_path, monkeypatch)
    try:
        # An anchor that is behind (a crash between the commit and the anchor) is caught up.
        tc.write_head_anchor(path, _rows()[1]["current_hash"], 2, _KEY)
        _write(ledger, 2)
        assert tc.read_head_anchor(path)["entries"] == len(_rows()) == 7
        assert ledger.verify_chain()["ok"]
    finally:
        ledger.close()


def test_an_anchor_signed_by_the_previous_key_is_replaced_after_a_rotation(tmp_path, monkeypatch):
    ledger, path = _anchored_ledger(tmp_path, monkeypatch)
    ledger.close()
    monkeypatch.setenv(att.ENV_KEY, _OTHER_KEY.decode())
    monkeypatch.setenv(att.ENV_KEYS_PREVIOUS, _KEY.decode())
    ledger = PostgreSQLLedger(**_PG)
    try:
        _write(ledger)
        anchor = tc.read_head_anchor(path)
        assert anchor["key_fingerprint"] == att.key_fingerprint(_OTHER_KEY)
        assert anchor["entries"] == len(_rows())
        assert ledger.verify_chain()["ok"]
    finally:
        ledger.close()


def test_writers_at_the_same_time_raise_no_alarm_and_leave_the_newest_head(tmp_path, monkeypatch):
    """Each writer has its own ledger object, as separate processes would."""
    first, path = _anchored_ledger(tmp_path, monkeypatch)
    ledgers = [first] + [PostgreSQLLedger(**_PG) for _ in range(3)]
    try:
        errors = []

        def work(ledger):
            try:
                _write(ledger, 15)
            except Exception as exc:
                errors.append(repr(exc))

        threads = [threading.Thread(target=work, args=(ledger,)) for ledger in ledgers]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []
        rows = _rows()
        anchor = tc.read_head_anchor(path)
        assert len(rows) == 5 + 4 * 15
        assert (anchor["entries"], anchor["head"]) == (len(rows), rows[-1]["current_hash"])
    finally:
        for ledger in ledgers:
            ledger.close()
