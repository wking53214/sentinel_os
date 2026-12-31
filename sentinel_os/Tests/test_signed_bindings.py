"""
test_signed_bindings -- the ledger signs its cassette bindings, and the checkers expect it.

A cassette_binding decides which content may use a version label, and the first one wins. The
harness bound without a name, so nothing signed the row, and whoever could insert one could
claim a label first. The ledger now signs each binding, and a binding_attestation row says that
from there on one with no name or no signature is not one it wrote.

Requires a live Postgres (PG_CONFIG in Tests/conftest.py) whose user may create databases.
"""

import pytest

import twin_custody as tc
from Tests.test_anchor_guard import _KEY, world  # noqa: F401  (fixture)
from Tests.test_signed_decisions import _insert, _rows, harness, verify_receipts  # noqa: F401
from canonical_fields import BINDING_ATTESTATION_RECORD_KIND
from governance import authorized_by_attestation as att
from governance.ledger_postgres import BINDING_SERVICE

KEY = _KEY.encode()
LABEL = "mortgage:next:2.0.0"
MINE, THEIRS = "a" * 64, "b" * 64


def _of(run, kind):
    return [r for r in _rows(run) if r["record_kind"] == kind]


def _forge(run, kind="cassette_binding", **changes):
    """A row added by somebody who may insert and has no key: its plain chain is correct."""
    rows = _rows(run)
    row = {**{c: None for c in tc.SHIPPED_COLUMNS}, "record_kind": kind, "action_type": kind,
           "node": "n", "previous_value": 0.0, "applied_value": 0.0, "reason": "forged",
           "data": {"required_from": "2001-01-01"}, **changes,
           "previous_hash": rows[-1]["current_hash"] if rows else "genesis"}
    if kind == "cassette_binding":
        row = {**row, "cassette_version": LABEL, "cassette_hash": THEIRS, "cassette_code_hash": THEIRS}
    row["current_hash"] = tc.recompute_current_hash(row)
    _insert(run, row)
    return _rows(run)[-1]["id"]


def test_the_harness_binds_with_a_signature_and_the_marker_is_written_once(world, harness):  # noqa: F811
    _, run, _ = world
    started = harness()
    harness()
    rows = _rows(run)
    assert [r["record_kind"] for r in rows] == [
        "attestation_policy", BINDING_ATTESTATION_RECORD_KIND, "cassette_binding",
        "decision_attestation"]
    assert rows[2]["authorized_by"] == BINDING_SERVICE
    for row in rows[1:3]:
        assert tc.verify_row_attestation(row, KEY)[0] == att.STATUS_OK
    assert started.ledger.verify_chain()["ok"] and tc.verify_rows(rows, KEY) is None


@pytest.mark.parametrize("field", ["cassette_version", "cassette_hash", "cassette_code_hash"])
def test_the_signature_covers_what_was_bound(world, field):  # noqa: F811
    open_ledger, run, _ = world
    open_ledger().bind_cassette_version(LABEL, MINE, MINE)
    [row] = _of(run, "cassette_binding")
    assert tc.verify_row_attestation({**row, field: THEIRS}, KEY)[0] == att.STATUS_INVALID


def test_a_name_the_caller_gives_is_kept(world):  # noqa: F811
    open_ledger, run, _ = world
    open_ledger().bind_cassette_version(LABEL, MINE, MINE, authorized_by="role:compliance")
    assert _of(run, "cassette_binding")[0]["authorized_by"] == "role:compliance"


@pytest.mark.parametrize("changes, missing", [
    ({}, "no name and no signature"),
    ({"authorized_by": BINDING_SERVICE}, "carries no signature"),
])
def test_an_unsigned_binding_after_the_marker_is_unattested_everywhere(
        world, harness, changes, missing):  # noqa: F811
    _, run, anchor = world
    started = harness()
    forged = _forge(run, **changes)
    violations = started.ledger.verify_chain(mode="audit")["violations"]
    assert len(violations) == 1, violations
    assert violations[0].startswith(f"Entry {forged}: UNATTESTED") and missing in violations[0]
    rows = _rows(run)
    for keys in (None, KEY):
        failing = tc.verify_rows(rows, keys)
        assert failing[:2] == (forged, tc.VIOLATION_UNATTESTED) and missing in failing[2]
    assert verify_receipts.verify(rows, tc.read_head_anchor(str(anchor)),
                                  att.KeySet(KEY))[:2] == (tc.VIOLATION_UNATTESTED, forged)


def test_a_binding_made_before_the_marker_still_binds_and_verifies(world, monkeypatch):  # noqa: F811
    open_ledger, run, _ = world
    with monkeypatch.context() as before:
        before.delenv(tc.HEAD_ANCHOR_ENV)
        before.delenv(att.ENV_KEY)
        before.setenv(att.ENV_DEV_OVERRIDE, "1")
        open_ledger().bind_cassette_version(LABEL, MINE, MINE)
    [old] = _rows(run)
    assert old["authorized_by"] is None
    monkeypatch.delenv(tc.HEAD_ANCHOR_ENV)
    ledger = open_ledger()
    assert ledger.bind_cassette_version(LABEL, MINE, MINE)["existing_hash"] == old["current_hash"]
    with pytest.raises(ValueError, match="binding conflict"):
        ledger.bind_cassette_version(LABEL, THEIRS, MINE)
    assert len(_of(run, "cassette_binding")) == 1
    assert len(_of(run, BINDING_ATTESTATION_RECORD_KIND)) == 1
    assert ledger.verify_chain()["ok"] and tc.verify_rows(_rows(run), KEY) is None


def test_a_marker_added_by_hand_does_not_stand_in_for_the_real_one(world):  # noqa: F811
    open_ledger, run, _ = world
    ledger = open_ledger()
    _forge(run, BINDING_ATTESTATION_RECORD_KIND, authorized_by=BINDING_SERVICE,
           authorized_by_sig=f"abv3.{att.key_fingerprint(KEY)}.{'0' * 64}")
    ledger.bind_cassette_version(LABEL, MINE, MINE)
    markers = _of(run, BINDING_ATTESTATION_RECORD_KIND)
    assert [tc.verify_row_attestation(m, KEY)[0] for m in markers] == [
        att.STATUS_INVALID, att.STATUS_OK]
