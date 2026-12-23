"""The CNS gate contract across the decision lifecycle, end to end.

A governed decision is made by the harness, stamped by the ledger writer
with a CNS gate record (name, position, outcome) and a CNS subject digest,
persisted in PostgreSQL, and later re-read by the primary verifier and by
the twin. These tests hold each hand-off to the same interpretation of the
same decision, against a live database, with expected values written out
by hand rather than computed by the code under test.
"""
import os
import sys
import uuid

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_governance_harness_stress import PG_CONFIG, _episode, requires_pg  # noqa: E402


# ---------------------------------------------------------------------------
# Step 1: the harness records the decision it made
# ---------------------------------------------------------------------------

class _Decider:
    def __init__(self, safe):
        self.safe = safe

    def safety_check(self, action, details):
        return {"safe": self.safe, "reasoning": "stub", "model_identity": None, "cost": None}


def _governed_row(safe):
    """Run one governed episode through a real harness and ledger with a
    decider answering `safe`; return (harness result, ledger output)."""
    from cassette_interface import CassetteConfig
    from cassettes.mortgage_cassette import MortgageCassette
    from governance.ledger_postgres import PostgreSQLLedger
    from governance_harness import GovernanceHarness

    tag = uuid.uuid4().hex[:8]

    class _Cassette(MortgageCassette):
        def get_config(self):
            return CassetteConfig(name=f"cns-{tag}", version="1.0.0",
                                  description="d", domain="mortgage")

    harness = GovernanceHarness(PG_CONFIG, _Cassette())
    harness.decider = _Decider(safe)
    try:
        result = harness.process(_episode(f"cns-{tag}", mismatch=True), issue_count=1)
    finally:
        harness.shutdown()
    ledger = PostgreSQLLedger(host="localhost", dbname="iceberg",
                              user="iceberg", password="iceberg")
    try:
        rows = ledger.get_decisions(cassette_version=f"mortgage:cns-{tag}:1.0.0", limit=5)
    finally:
        ledger.close()
    assert len(rows) == 1, rows
    return result, rows[0]["output"]


@requires_pg
@pytest.mark.parametrize("safe", ["yes", "true", 1, [True]])
def test_a_truthy_non_bool_answer_is_blocked_and_recorded_as_a_terminal_breach(safe):
    result, output = _governed_row(safe)
    assert result["governance_blocked"] is True
    # The row says what the harness decided, in Sentinel's words and in CNS's.
    assert output["approved"] is False
    assert output["gate"]["outcome"] == "terminal_breach"


@requires_pg
def test_a_genuine_approval_is_recorded_as_pass():
    result, output = _governed_row(True)
    assert result["governance_approved"] is True
    assert output["approved"] is True
    assert output["gate"]["outcome"] == "pass"


# ---------------------------------------------------------------------------
# Step 2: the writer binds only what jsonb will hand back unchanged
# ---------------------------------------------------------------------------

# contracts/digest-vectors.json from CNS at the pinned commit
# 37e336a9ce82f34c26e4e4d7d9ae9666596b5604 (tag v4.5.1), copied byte for byte.
# CNS publishes these as the normative digest of each content; they are the
# independent expectation here, not a value this repository computed.
VECTORS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures",
                       "cns_digest_vectors_v4.4.0.json")
VECTORS_SHA256 = "2cf3f22b1ced7bba44e8c3ca07046b2645361c909f5e87b2cca2fe6e60c99d59"
_PG = dict(host="localhost", port=5432, dbname="iceberg", user="iceberg", password="iceberg")


def _vectors():
    import hashlib
    import json
    with open(VECTORS, "rb") as fh:
        raw = fh.read()
    assert hashlib.sha256(raw).hexdigest() == VECTORS_SHA256, "the vendored CNS vectors were edited"
    return json.loads(raw)


def _through_jsonb(content):
    """content as PostgreSQL's jsonb hands it back, or the database's refusal."""
    import json
    import psycopg2
    conn = psycopg2.connect(connect_timeout=2, **_PG)
    try:
        cur = conn.cursor()
        try:
            cur.execute("SELECT %s::jsonb", (json.dumps(content),))
        except psycopg2.Error as exc:
            return exc
        return cur.fetchone()[0]
    finally:
        conn.close()


def test_the_installed_cns_digest_matches_every_published_vector():
    from cns.gate import subject_digest
    data = _vectors()
    assert data["digest_version"] == "cns-digest/1"
    assert len(data["vectors"]) == 38
    for vector in data["vectors"]:
        assert subject_digest(vector["content"]) == vector["digest"], vector["name"]


@requires_pg
def test_the_writer_refuses_exactly_the_published_vectors_jsonb_would_change():
    """The refusal rule against two oracles it does not share code with:
    PostgreSQL's own jsonb, and CNS's published digests."""
    from cns.gate import subject_digest
    from governance.ledger_postgres import jsonb_unfaithful
    refused = set()
    for vector in _vectors()["vectors"]:
        back = _through_jsonb(vector["content"])
        survives = not isinstance(back, Exception) and subject_digest(back) == vector["digest"]
        assert survives == (jsonb_unfaithful(vector["content"]) is None), vector["name"]
        if not survives:
            refused.add(vector["name"])
    # Written out by hand: the two vectors this rule exists for.
    assert refused == {"float_exponents", "nul_and_control_characters"}


@requires_pg
def test_the_float_rule_agrees_with_jsonb_across_magnitudes():
    import random
    from cns.gate import subject_digest
    from governance.ledger_postgres import jsonb_unfaithful
    rng = random.Random(20261213)
    values = [9999999999999998.0, 1e16, -1e16, 1e16 - 2, 1.0000000000000002e16,
              1e15, 123456789012345.6, 5e-324, -0.0, 1e-7, 2.0 ** 53, 2.0 ** 54]
    values += [rng.uniform(1, 10) * 10.0 ** rng.randint(-30, 30) * rng.choice((1, -1))
               for _ in range(300)]
    content = {f"k{i}": v for i, v in enumerate(values)}
    back = _through_jsonb(content)
    for key, value in content.items():
        changed = subject_digest({"v": back[key]}) != subject_digest({"v": value})
        assert changed == (jsonb_unfaithful(value) is not None), (key, value, back[key])


def _ledger_rows(cur_sql="SELECT COUNT(*) FROM ledger_entries"):
    import psycopg2
    conn = psycopg2.connect(connect_timeout=2, **_PG)
    try:
        cur = conn.cursor()
        cur.execute(cur_sql)
        return cur.fetchall()
    finally:
        conn.close()


@requires_pg
@pytest.mark.parametrize("input_data", [
    {"call_sid": "BIG", "balance": 1e16},
    {"call_sid": "BIG", "nested": {"rows": [1, 2, -1.5e300]}},
    {"call_sid": "NUL", "note": "a\x00b"},
    {"call_sid": "NUL", "a\x00b": 1},
])
def test_input_jsonb_would_change_is_refused_before_any_row_is_written(test_ledger, input_data):
    from test_verdict_receipts import _params, _record
    before = _ledger_rows()[0][0]
    with pytest.raises(ValueError, match="would not be stored as given"):
        test_ledger.append_decision(_record(input_data=input_data), governance_params=_params())
    assert _ledger_rows()[0][0] == before


@requires_pg
def test_the_largest_float_jsonb_keeps_is_bound_and_verified_by_all_three(test_ledger):
    """Before Step 2, `1e16` here was written and then reported by the primary
    verifier as both a content hash mismatch and TRANSPLANTED: an honest row
    indistinguishable from tampering. Just below the line it round-trips."""
    import twin_custody as tc
    from cns.gate import subject_digest
    from test_verdict_receipts import _params, _record, _rows
    assert test_ledger.append_decision(
        _record(input_data={"call_sid": "EDGE", "balance": 9999999999999998.0, "rate": 1e-7}),
        governance_params=_params())
    row = _rows("record_kind = 'governance_decision'")[-1]
    assert row["subject_digest"] == subject_digest({"call_sid": "EDGE", "balance": 9999999999999998.0,
                                                    "rate": 1e-7})
    assert test_ledger.verify_chain()["ok"]
    assert tc.deep_verify_row(row) == (True, None)


# ---------------------------------------------------------------------------
# Step 3: the primary verifier and the twin re-derive the CNS gate record
# ---------------------------------------------------------------------------
#
# Each attack edits a real written decision and recomputes current_hash, the
# attacker the subject binding is already built against: the chain is fooled,
# so only a check that re-derives the verdict from the content can see it.

def _breach_then_pass(ledger):
    """Two real decisions: a refusal, then an approval. Returns their rows."""
    from test_verdict_receipts import _params, _record, _rows
    params = _params()
    assert ledger.append_decision(_record(output={"safe": False, "risk_level": "high"}),
                                  governance_params=params)
    assert ledger.append_decision(_record(output={"approved": True}), governance_params=params)
    return _rows("record_kind = 'governance_decision'")[-2:]


def _rehash(row):
    import twin_custody as tc
    row["current_hash"] = tc.recompute_current_hash(row)
    return row


# The stored gate record of the refusal row is, by hand:
#   {"name": "ivr:standard-ivr:2.0.2", "position": "omega", "outcome": "terminal_breach"}
GATE_ATTACKS = {
    "pass_over_a_refusal": {"outcome": "pass"},
    "retry_over_a_refusal": {"outcome": "retry"},
    "outcome_outside_the_cns_vocabulary": {"outcome": "PASS"},
    "alpha_position": {"position": "alpha"},
    "another_cassettes_gate": {"name": "ivr:lenient-ivr:9.9.9"},
}


@requires_pg
@pytest.mark.parametrize("attack", sorted(GATE_ATTACKS))
def test_a_substituted_gate_record_is_transplanted_for_the_witness(test_ledger, attack):
    import copy
    import twin_custody as tc
    refusal, _ = _breach_then_pass(test_ledger)
    assert refusal["decision_output"]["gate"] == {
        "name": "ivr:standard-ivr:2.0.2", "position": "omega", "outcome": "terminal_breach"}
    assert tc.deep_verify_row(refusal) == (True, None)
    forged = copy.deepcopy(refusal)
    forged["decision_output"]["gate"].update(GATE_ATTACKS[attack])
    _rehash(forged)
    ok, detail = tc.deep_verify_row(forged)
    assert not ok and detail.startswith(tc.VIOLATION_TRANSPLANTED), detail


@requires_pg
def test_a_pass_over_a_refusal_is_transplanted_for_the_primary_verifier(test_ledger):
    import json
    from test_verdict_receipts import _tamper_last_row
    _, approval = _breach_then_pass(test_ledger)
    # Turn the newest row (an approval) into a refusal while leaving its PASS
    # gate record standing, and rehash it so the chain stays self-consistent.
    approval["decision_output"]["approved"] = False
    _rehash(approval)
    _tamper_last_row(decision_output=json.dumps(approval["decision_output"]),
                     current_hash=approval["current_hash"])
    result = test_ledger.verify_chain(mode="audit")
    assert not result["ok"]
    assert any("TRANSPLANTED" in v and "gate record" in v for v in result["violations"]), \
        result["violations"]
    assert not any("content hash mismatch" in v for v in result["violations"])


@requires_pg
def test_stripping_the_binding_after_binding_began_is_transplanted_for_both(test_ledger):
    import json
    import twin_custody as tc
    from test_verdict_receipts import _rows, _tamper_last_row
    refusal, approval = _breach_then_pass(test_ledger)
    output = {k: v for k, v in approval["decision_output"].items() if k != "gate"}
    approval["decision_output"] = output
    approval["subject_digest"] = None
    _rehash(approval)
    _tamper_last_row(decision_output=json.dumps(output), subject_digest=None,
                     current_hash=approval["current_hash"])
    # Each row alone looks like one written before receipts.
    assert tc.deep_verify_row(approval) == (True, None)
    # The chain does not: a bound decision came first.
    failing = tc.verify_rows(_rows())
    assert failing is not None and failing[1] == tc.VIOLATION_TRANSPLANTED, failing
    assert failing[0] == approval["id"] and "unbound decision" in failing[2]
    result = test_ledger.verify_chain(mode="audit")
    assert any("TRANSPLANTED" in v and "unbound decision" in v for v in result["violations"]), \
        result["violations"]
    assert not any("content hash mismatch" in v for v in result["violations"])


@requires_pg
def test_a_gate_record_without_its_subject_digest_is_transplanted(test_ledger):
    import copy
    import twin_custody as tc
    refusal, _ = _breach_then_pass(test_ledger)
    forged = copy.deepcopy(refusal)
    forged["subject_digest"] = None
    _rehash(forged)
    ok, detail = tc.deep_verify_row(forged)
    assert not ok and detail.startswith(tc.VIOLATION_TRANSPLANTED) and "no subject_digest" in detail


@requires_pg
def test_both_verifiers_accept_honest_bound_decisions_and_agree(test_ledger):
    import twin_custody as tc
    from test_verdict_receipts import _rows
    _breach_then_pass(test_ledger)
    _breach_then_pass(test_ledger)
    assert test_ledger.verify_chain()["ok"]
    assert tc.verify_rows(_rows()) is None


def test_a_ledger_written_before_receipts_still_verifies():
    """The historical fixture: decisions with no subject_digest and no gate
    record, never bound, so nothing here applies to them."""
    import twin_custody as tc
    from test_verdict_receipts import _fixture_rows
    rows = _fixture_rows()
    assert any(r["record_kind"] == "governance_decision" for r in rows)
    assert not any(r.get("subject_digest") for r in rows)
    assert tc.verify_rows(rows) is None
