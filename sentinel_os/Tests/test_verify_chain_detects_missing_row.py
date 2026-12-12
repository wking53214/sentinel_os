"""A row removed from the middle of the ledger must be reported by verify_chain.

Each row stores the hash of the row before it. verify_chain walks the table in
order and compares every stored link to the hash it just computed for the row
above. Removing a row from the middle leaves every remaining row internally
consistent (each row's own hash still matches its own content), so the link
comparison is the only thing that sees the gap. Before this file, nothing in
the suite failed when that comparison was switched off.

Real PostgreSQL. The deletion is done the way an attacker with table-owner
rights would do it: row-level triggers disabled for the statement, then
re-enabled (always, even when an assertion fails, so the shared database is
left as the fixture expects).
"""
import psycopg2
import pytest

from Tests.conftest import PG_CONFIG as RAW_PG_CONFIG

LINK_VIOLATION = "chain broken (prev_hash mismatch)"


def _write_rows(ledger, count):
    for n in range(count):
        assert ledger.append("threshold_adjust", "billing_queue", 0.5, 0.6 + n / 100,
                             f"row {n}", {"why": f"row {n}"})


def _ids(ledger):
    conn = psycopg2.connect(connect_timeout=2, **RAW_PG_CONFIG)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM ledger_entries ORDER BY id")
            return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def _delete_row_as_owner(row_id):
    conn = psycopg2.connect(connect_timeout=2, **RAW_PG_CONFIG)
    conn.autocommit = True
    try:
        cur = conn.cursor()
        cur.execute("ALTER TABLE ledger_entries DISABLE TRIGGER USER;")
        try:
            cur.execute("DELETE FROM ledger_entries WHERE id = %s", (row_id,))
            assert cur.rowcount == 1
        finally:
            cur.execute("ALTER TABLE ledger_entries ENABLE TRIGGER USER;")
    finally:
        conn.close()


def test_an_untouched_chain_has_no_link_violation(test_ledger):
    _write_rows(test_ledger, 4)
    result = test_ledger.verify_chain(mode="audit")
    assert result["ok"] is True, result
    assert result["violations"] == []


def test_a_row_deleted_from_the_middle_is_reported_at_the_row_after_the_gap(test_ledger):
    _write_rows(test_ledger, 4)
    ids = _ids(test_ledger)
    # A fresh ledger may already hold a bootstrap row, so count from the table.
    assert len(ids) >= 4, ids
    _delete_row_as_owner(ids[1])

    result = test_ledger.verify_chain(mode="audit")

    assert result["ok"] is False, result
    link_violations = [v for v in result["violations"] if LINK_VIOLATION in v]
    # Exactly one gap, reported against the first row that follows it. Rows
    # after that one still link to each other, so they stay quiet.
    assert link_violations == [f"Entry {ids[2]}: {LINK_VIOLATION}"], result["violations"]


def test_the_first_row_deleted_is_reported_because_the_chain_must_start_at_genesis(test_ledger):
    _write_rows(test_ledger, 3)
    ids = _ids(test_ledger)
    assert len(ids) >= 3, ids
    _delete_row_as_owner(ids[0])

    result = test_ledger.verify_chain(mode="audit")

    assert result["ok"] is False, result
    link_violations = [v for v in result["violations"] if LINK_VIOLATION in v]
    assert link_violations == [f"Entry {ids[1]}: {LINK_VIOLATION}"], result["violations"]


def test_the_default_strict_mode_raises_on_a_missing_row(test_ledger):
    _write_rows(test_ledger, 4)
    ids = _ids(test_ledger)
    _delete_row_as_owner(ids[1])

    with pytest.raises(Exception, match="chain broken"):
        test_ledger.verify_chain()
