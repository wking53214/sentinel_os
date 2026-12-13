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
# 3c3321710eba7549bd13ee4c7e227399e4021722 (tag v4.4.0), copied byte for byte.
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
