"""A row whose writer always names someone, naming no one, does not verify.

The hash chain is unkeyed, so whoever may INSERT can add a row that links and
hashes correctly. Only a signature stops them, and it covers a name: a contract
approval, a supersession or a human selection added with no name had no
signature to miss, and verified. Decisions are held to their own rule
(test_signed_decisions.py); these kinds are held to it from the
attestation_policy marker, in verify_chain and in the witness alike.

Needs the live test database, like test_verdict_receipts.py, whose helpers
these tests use.
"""

import json

import psycopg2
import pytest

import twin_custody as tc
from canonical_fields import ALWAYS_NAMED_KINDS, CONTRACT_CANONICAL_FIELDS
from governance.ledger_postgres import PostgreSQLLedger
from Tests.test_verdict_receipts import (_KEY, _PG, _enforcement_off_no_key, _enforcement_on,
                                         _fresh_ledger, _params, _record, _rows)


def _insert(kind, name=None):
    """Add a row of `kind` with a correct link and hash by plain INSERT, no key."""
    row = {c: None for c in tc.SHIPPED_COLUMNS}
    data = {"record_kind": kind, **{f: "x" for f in CONTRACT_CANONICAL_FIELDS.get(kind, ())}}
    row.update(record_kind=kind, action_type=kind, node="ledger", reason="forged", data=data,
               cassette_version="v", decision_output={"approved": True}, authorized_by=name,
               previous_hash=(_rows() or [{"current_hash": "genesis"}])[-1]["current_hash"])
    row["current_hash"] = tc.recompute_current_hash(row)
    cols = [c for c in tc.SHIPPED_COLUMNS if c not in ("id", "timestamp")]
    conn = psycopg2.connect(connect_timeout=2, **_PG)
    try:
        conn.cursor().execute(  # nosec B608 -- SHIPPED_COLUMNS is a fixed code-defined list
            f"INSERT INTO ledger_entries ({', '.join(cols)}) "
            f"VALUES ({', '.join(['%s'] * len(cols))})",
            [json.dumps(row[c]) if isinstance(row[c], dict) else row[c] for c in cols])
        conn.commit()
    finally:
        conn.close()
    return _rows()[-1]["id"]


def _unattested(ledger):
    """(ids verify_chain refuses as UNATTESTED, the first id the witness does)."""
    violations = ledger.verify_chain(mode="audit")["violations"]
    assert all("UNATTESTED" in v for v in violations), violations
    failing = tc.verify_rows(_rows(), keys=_KEY)
    assert failing is None or failing[1] == tc.VIOLATION_UNATTESTED, failing
    return ([int(v.split(":")[0].split()[1]) for v in violations],
            None if failing is None else failing[0])


@pytest.fixture
def ledger(monkeypatch):
    _enforcement_on(monkeypatch)
    ledger = _fresh_ledger()
    yield ledger
    ledger.close()


@pytest.mark.parametrize("name", [None, ""])
@pytest.mark.parametrize("kind", ALWAYS_NAMED_KINDS)
def test_a_nameless_row_of_a_named_kind_is_unattested_and_stays_so(ledger, kind, name):
    forged = _insert(kind, name)
    assert _unattested(ledger) == ([forged], forged)
    assert ledger.append("threshold_adjust", "billing_queue", 0.5, 0.6, "a later write", {})
    assert _unattested(ledger) == ([forged], forged)


def test_the_list_holds_every_kind_whose_writer_always_names_someone():
    assert set(ALWAYS_NAMED_KINDS) == {
        "decision_supersession", "human_selection", "contract_approval",
        "regulatory_cassette_inserted", "regulatory_cassette_removed", "floor_policy",
        "reviewer_revocation", "custodian_checkpoint", "anchor_reseal", "decision_attestation",
        "binding_attestation", "evidence_attestation", "bar_commitment", "bar_notice", "bar_roster"}


def test_rows_the_writers_append_still_verify(ledger):
    assert ledger.append_decision(_record(), governance_params=_params())
    decision = _rows()[-1]
    ledger.supersede_decision(decision["id"], "role:credit-officer", "corrected", {"safe": True})
    ledger.record_human_selection(decision["current_hash"], "concur", "role:reviewer")
    ledger.record_contract_approval("c:1", "acme", "A1", "granted", "role:privacy", "r",
                                    "processor", "s", "2026-12-30")
    ledger.record_regulatory_disclosure("lens:1", "Reg X", "check", "flag", "subject", {"n": 1})
    assert _rows()[-1]["authorized_by"] == "sentinel_os:record_regulatory_disclosure", "its caller named no one"
    assert _unattested(ledger) == ([], None)


def test_rows_before_enforcement_are_untouched(monkeypatch):
    _enforcement_off_no_key(monkeypatch)
    _fresh_ledger().close()
    _insert("contract_approval")
    _enforcement_on(monkeypatch)
    ledger = PostgreSQLLedger(**_PG)
    try:
        assert _rows()[-1]["record_kind"] == "evidence_attestation"
        assert _unattested(ledger) == ([], None)
        forged = _insert("contract_approval")
        assert _unattested(ledger) == ([forged], forged)
    finally:
        ledger.close()
