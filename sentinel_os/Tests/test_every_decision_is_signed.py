"""A row put in the ledger without the signing key does not verify.

The hash chain is unkeyed: anyone who may INSERT can compute a row that links
and hashes correctly. The signature is what they cannot make, and it covers a
claim. The governed lane claimed no one, so its decisions were never signed
and a forged one was never missed. It now names itself on every decision, and
from its first signed one a decision that names no one is UNATTESTED, in
verify_chain and in the witness alike. The other rows no writer leaves
nameless are held to it from the attestation_policy marker.

Needs the live test database, like test_verdict_receipts.py, whose helpers
these tests use.
"""

import json

import psycopg2
import pytest

import twin_custody as tc
from canonical_fields import gate_record
from cns.gate import subject_digest
from governance import authorized_by_attestation as att
from governance.ledger_postgres import PostgreSQLLedger
from Tests.test_verdict_receipts import (_KEY, _OTHER_KEY, _PG, _enforcement_off_no_key,
                                         _enforcement_on, _fresh_ledger, _params, _record, _rows)
from Tests.test_governance_harness import PG_CONFIG, StubDecider, _clean_episode

LANE = "harness:governance"
_forged = iter(range(1, 100_000))


def _decide(ledger):
    """One decision as the governed lane names it."""
    assert ledger.append_decision(
        _record(authorized_by=LANE), governance_params=_params())


def _insert(row):
    """Put `row` at the end of the chain with a correct link and hash, by
    plain INSERT: what a holder of the restricted login can do, no key."""
    row = dict(row, previous_hash=_rows()[-1]["current_hash"])
    row["current_hash"] = tc.recompute_current_hash(row)
    cols = [c for c in tc.SHIPPED_COLUMNS if c not in ("id", "timestamp")]
    conn = psycopg2.connect(connect_timeout=2, **_PG)
    try:
        conn.cursor().execute(  # nosec B608 -- SHIPPED_COLUMNS is a fixed code-defined list
            f"INSERT INTO ledger_entries ({', '.join(cols)}) "
            f"VALUES ({', '.join(['%s'] * len(cols))})",
            [json.dumps(row[c]) if isinstance(row[c], (dict, list)) else row[c] for c in cols])
        conn.commit()
    finally:
        conn.close()
    return _rows()[-1]["id"]


def _forged_approval(**kw):
    """A genuine refusal, turned into an approval of something else."""
    row = dict(_rows("record_kind = 'governance_decision'")[-1])
    row["call_sid"] = f"FORGED-{next(_forged):05d}"
    row["input_data"] = dict(row["input_data"], call_sid=row["call_sid"])
    row["subject_digest"] = subject_digest(row["input_data"])
    output = dict(row["decision_output"], safe=True)
    output["gate"] = gate_record(output, row["cassette_version"])
    row.update(decision_output=output, authorized_by=None, authorized_by_sig=None)
    row.update(kw)
    return row


def _bare(kind, **kw):
    row = {c: None for c in tc.SHIPPED_COLUMNS}
    row.update(record_kind=kind, action_type=kind, node="ledger", reason="forged",
               data={"record_kind": kind}, cassette_version="ivr:standard-ivr:2.0.2")
    row.update(kw)
    return row


def _unattested(ledger):
    """The row ids each verifier refuses as UNATTESTED: (primary, witness).
    The primary names every one, the witness stops at the first."""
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


# --- the writer ------------------------------------------------------------

@pytest.mark.parametrize("safe", [True, False])
def test_the_governed_lane_signs_every_decision_it_writes(ledger, safe):
    from cassettes.mortgage_cassette import MortgageCassette
    from governance_harness import GovernanceHarness
    harness = GovernanceHarness(PG_CONFIG, MortgageCassette())
    try:
        harness.decider = StubDecider(safe=safe)
        harness.process(_clean_episode("E-governed", mismatch=True), issue_count=1)
    finally:
        harness.shutdown()
    [row] = _rows("record_kind = 'governance_decision'")
    assert row["authorized_by"] == LANE
    assert tc.verify_row_attestation(row, _KEY)[0] == att.STATUS_OK
    assert _unattested(ledger) == ([], None)


def test_a_decision_that_names_no_one_is_refused_once_the_lane_signs(ledger):
    """Written, it would be reported as a forgery."""
    assert ledger.append_decision(_record(), governance_params=_params())
    _decide(ledger)
    before = len(_rows())
    with pytest.raises(ValueError, match="authorized_by is required"):
        ledger.append_decision(_record(), governance_params=_params())
    assert len(_rows()) == before
    assert _unattested(ledger) == ([], None)


def test_a_keyless_development_ledger_still_verifies(monkeypatch):
    """Nothing is signed under the dev override, so nothing is required."""
    _enforcement_off_no_key(monkeypatch)
    ledger = _fresh_ledger()
    try:
        _decide(ledger)
        assert _rows()[-1]["authorized_by_sig"] is None
        assert ledger.append_decision(_record(), governance_params=_params())
        assert ledger.verify_chain()["ok"]
    finally:
        ledger.close()


# --- forged rows -----------------------------------------------------------

def test_a_forged_approval_is_unattested_and_stays_so(ledger):
    _decide(ledger)
    forged = _insert(_forged_approval())
    assert _unattested(ledger) == ([forged], forged)
    _decide(ledger)                     # the next honest write does not cover it
    assert _unattested(ledger) == ([forged], forged)


@pytest.mark.parametrize("claim,signature", [
    (None, "abv3." + "0" * 16 + "." + "0" * 64),   # a signature over no claim
    ("", "0" * 64),
    (LANE, None),                                  # the service's name, unsigned
])
def test_a_forged_approval_cannot_dress_itself_as_signed(ledger, claim, signature):
    _decide(ledger)
    forged = _insert(_forged_approval(authorized_by=claim, authorized_by_sig=signature))
    assert _unattested(ledger) == ([forged], forged)


def test_a_made_up_or_borrowed_signature_does_not_verify(ledger):
    _decide(ledger)
    genuine = _rows()[-1]
    for signature in (f"abv3.{att.key_fingerprint(_KEY)}." + "0" * 64,
                      genuine["authorized_by_sig"]):
        forged = _insert(_forged_approval(authorized_by=LANE, authorized_by_sig=signature))
        assert any(v.startswith(f"Entry {forged}: authorized_by attestation invalid")
                   for v in ledger.verify_chain(mode="audit")["violations"])
        assert tc.verify_rows(_rows(), keys=_KEY) is not None


@pytest.mark.parametrize("row", [
    _bare("contract_approval", data={
        "counterparty": "acme", "approval_id": "A1", "state": "granted",
        "recipient": "r", "recipient_class": "c", "scope": "s",
        "granted_at": "2026-12-30", "expires_at": "", "revoked_at": ""}),
    _bare("human_selection", decision_hash="a" * 64, decision_output={"output": {}},
          data={"human_selection": "accepted"}),
    _bare("decision_supersession", supersedes_id=2, supersedes_hash="a" * 64,
          decision_output={"approved": True}),
    _bare("regulatory_cassette_removed", data={"mode": "live", "regulation": "r"}),
    _bare("floor_policy", data={"floor": "lens", "level": "report", "set_at": "2026"}),
], ids=lambda row: row["record_kind"])
def test_other_rows_no_writer_leaves_nameless_are_unattested(ledger, row):
    """From the marker on: no decision need have been written."""
    forged = _insert(row)
    assert _unattested(ledger) == ([forged], forged)


def test_rows_the_writer_may_leave_nameless_still_verify(ledger):
    """A base row names no one by design, and a disclosure may name no one."""
    assert ledger.append("threshold_adjust", "billing_queue", 0.5, 0.6, "tuned", {})
    ledger.record_regulatory_disclosure(
        "regulatory:x:1.0", "Reg X", "check", "flag", "subject", {"finding": 1})
    assert _rows()[-1]["authorized_by"] is None
    assert _unattested(ledger) == ([], None)


# --- chains written before -------------------------------------------------

def test_unsigned_decisions_from_before_are_not_judged(ledger):
    """An older chain: a harness since removed signed decisions under its own
    name, then the governed lane wrote honest ones that name no one."""
    assert ledger.append_decision(
        _record(authorized_by="harness:production"), governance_params=_params())
    assert ledger.append_decision(_record(), governance_params=_params())
    assert _unattested(ledger) == ([], None)
    _decide(ledger)
    assert _unattested(ledger) == ([], None)
    forged = _insert(_forged_approval())
    assert _unattested(ledger) == ([forged], forged)


def test_a_key_rotation_does_not_restart_the_rule(ledger, monkeypatch):
    _decide(ledger)
    monkeypatch.setenv(att.ENV_KEYS_PREVIOUS, _KEY.decode())
    monkeypatch.setenv(att.ENV_KEY, _OTHER_KEY.decode())
    rotated = PostgreSQLLedger(**_PG)
    try:
        forged = _insert(_forged_approval())
        violations = rotated.verify_chain(mode="audit")["violations"]
        assert len(violations) == 1 and violations[0].startswith(f"Entry {forged}: UNATTESTED")
    finally:
        rotated.close()


def test_the_name_the_rule_starts_from_is_frozen():
    """Chains already hold it: under another name they lose their cutover."""
    from canonical_fields import DECISION_WRITER_IDENTITY
    assert DECISION_WRITER_IDENTITY == LANE
