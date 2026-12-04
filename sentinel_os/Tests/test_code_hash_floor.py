"""
Code-hash floor: once a cassette version is bound with a code hash, a later
load of that version that presents no code hash is refused.

bind_cassette_version commits (cassette_hash, cassette_code_hash) to the
chain the first time a version string is seen and refuses a later bind with
different content. The code-hash half of that comparison used to be skipped
whenever the later load sent no code hash, so the check on decision code
could be switched off by leaving the hash out. These tests pin the floor,
and pin what was deliberately left alone.

Run: pytest Tests/test_code_hash_floor.py -q
"""
import pytest

CONTENT = "a" * 64
CODE = "b" * 64
OTHER_CODE = "c" * 64


def _bindings(ledger, version):
    conn = ledger.pool.getconn()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT cassette_hash, cassette_code_hash FROM ledger_entries "
            "WHERE record_kind = 'cassette_binding' AND cassette_version = %s ORDER BY id",
            (version,))
        rows = cursor.fetchall()
        conn.rollback()
        return rows
    finally:
        ledger.pool.putconn(conn)


def test_a_version_bound_with_a_code_hash_cannot_be_loaded_without_one(test_ledger):
    version = "mortgage:floor-test:1.0.0"
    assert test_ledger.bind_cassette_version(version, CONTENT, CODE)["status"] == "created"
    with pytest.raises(ValueError, match="binding conflict") as refused:
        test_ledger.bind_cassette_version(version, CONTENT, None)
    assert "code_hash=None" in str(refused.value)
    with pytest.raises(ValueError, match="binding conflict"):
        test_ledger.bind_cassette_version(version, CONTENT)
    # nothing was appended by the refused loads, and the chain still verifies
    assert _bindings(test_ledger, version) == [(CONTENT, CODE)]
    assert test_ledger.verify_chain()["ok"] is True


def test_the_same_code_hash_still_binds_and_a_different_one_is_still_refused(test_ledger):
    version = "mortgage:floor-test:1.0.1"
    test_ledger.bind_cassette_version(version, CONTENT, CODE)
    again = test_ledger.bind_cassette_version(version, CONTENT, CODE)
    assert again["status"] == "exists" and again["cassette_code_hash"] == CODE
    with pytest.raises(ValueError, match="binding conflict"):
        test_ledger.bind_cassette_version(version, CONTENT, OTHER_CODE)
    assert _bindings(test_ledger, version) == [(CONTENT, CODE)]


def test_a_version_first_bound_without_a_code_hash_is_unchanged(test_ledger):
    """Nothing was committed to compare against, so nothing is refused. The
    binding is not upgraded either: the first bind is the commitment."""
    version = "mortgage:floor-test:1.0.2"
    assert test_ledger.bind_cassette_version(version, CONTENT, None)["status"] == "created"
    assert test_ledger.bind_cassette_version(version, CONTENT, None)["status"] == "exists"
    later = test_ledger.bind_cassette_version(version, CONTENT, CODE)
    assert later["status"] == "exists" and later["cassette_code_hash"] is None
    assert _bindings(test_ledger, version) == [(CONTENT, None)]
