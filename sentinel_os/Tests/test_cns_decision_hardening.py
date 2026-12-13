"""A decision cannot change meaning between governance, the CNS-bound
writer, PostgreSQL custody and the two independent verifiers.

Hardening of the CNS decision contract (delivery record:
docs/delivery-records/APPLY_cns_decision_hardening.md). Each section names
the step it holds. Expected values come from PostgreSQL itself, from CNS's
published digest behaviour, or are written out by hand; none is computed by
the code under test.
"""
import json
import math
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_governance_harness_stress import requires_pg  # noqa: E402

_PG = dict(host="localhost", dbname="iceberg", user="iceberg", password="iceberg")


def _through_jsonb(content):
    """content as PostgreSQL's jsonb hands it back, or the database's refusal."""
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


def _hashed_text(value):
    """The text the content hash is taken over, as the writer renders it."""
    return json.dumps(value, sort_keys=True, default=str)


# ---------------------------------------------------------------------------
# Step 1: every jsonb field the content hash covers survives storage
# ---------------------------------------------------------------------------
#
# Before Step 1 only input_data was checked, and only for 1e16 and U+0000.
# -0.0 anywhere, or 1e16 in output, policy_parameters or ai_cost, was written
# and then reported as tampered by both verifiers; NaN or a lone surrogate
# outside input_data surfaced as a raw driver error at insert.

# Values PostgreSQL accepts and hands back unchanged, by the hashed text.
FAITHFUL = {
    "small_float": 1e-7,
    "subnormal": 5e-324,
    "largest_float_kept": 9999999999999998.0,
    "negative_large_float_kept": -9999999999999998.0,
    "big_int": 2 ** 63,
    "huge_int": 10 ** 30,
    "negative_int": -(2 ** 63),
    "control_characters": "\x01\x07\x1f\x7f",
    "line_separators": "a b c",
    "astral_and_combining": "\U0001F600é￿",
    "nested": {"rows": [[1, [2.5, {"k": None}]], {"": False}]},
    "empty": {"a": [], "b": {}, "c": ""},
}

# Values PostgreSQL rewrites or refuses, with what it does, by hand.
UNFAITHFUL = {
    "float_at_1e16": 1e16,              # comes back as the integer 10000000000000000
    "negative_float_at_1e16": -1.5e300,  # comes back as a long integer
    "nan": float("nan"),                 # refused: NaN is not JSON
    "infinity": float("inf"),            # refused
    "nul_in_value": "a\x00b",            # refused: jsonb holds no U+0000
    "lone_surrogate": "a\ud800b",        # refused: no UTF-8 encoding
}


@requires_pg
def test_the_stored_form_rule_agrees_with_postgresql_on_the_hashed_text():
    """The rule against an oracle it shares no code with: for each value,
    accepted exactly when jsonb hands back the text the writer hashes."""
    from governance.ledger_postgres import jsonb_stored_form
    cases = dict(FAITHFUL, **UNFAITHFUL, negative_zero=-0.0,
                 negative_zero_nested={"a": [-0.0, {"b": -0.0}]})
    for name, value in cases.items():
        content = {"v": value}
        back = _through_jsonb(content)
        try:
            stored = jsonb_stored_form(content, "output")
        except ValueError as exc:
            assert "would not be stored as given" in str(exc)
            assert isinstance(back, Exception) or _hashed_text(back) != _hashed_text(content), name
            assert name in UNFAITHFUL, name
            continue
        assert not isinstance(back, Exception), name
        assert _hashed_text(back) == _hashed_text(stored), name
        assert name not in UNFAITHFUL, name


def test_negative_zero_is_the_one_value_stored_rather_than_refused():
    from cns.gate import subject_digest
    from governance.ledger_postgres import jsonb_stored_form
    given = {"a": -0.0, "b": [-0.0, 1.5], "c": {"d": -0.0}}
    stored = jsonb_stored_form(given, "output")
    assert _hashed_text(stored) == '{"a": 0.0, "b": [0.0, 1.5], "c": {"d": 0.0}}'
    # CNS already encodes the two the same way, so the subject is unchanged.
    assert subject_digest(stored) == subject_digest(given)
    # The caller's mapping is not touched.
    assert math.copysign(1.0, given["a"]) == -1.0


CNS_REFUSES = {"nan", "infinity", "lone_surrogate"}

FIELDS = ("input_data", "policy_parameters", "output", "ai_cost")


def _with(field, key, value):
    from test_verdict_receipts import _record
    base = _record()
    current = dict(getattr(base, field) or {})
    current[key] = value
    return _record(**{field: current})


def _count():
    import psycopg2
    conn = psycopg2.connect(connect_timeout=2, **_PG)
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM ledger_entries")
        return cur.fetchone()[0]
    finally:
        conn.close()


@requires_pg
@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("name", sorted(UNFAITHFUL))
def test_a_value_jsonb_would_change_is_refused_in_every_hashed_field(test_ledger, field, name):
    from test_verdict_receipts import _params
    before = _count()
    # In input_data, CNS itself refuses NaN, the infinities and a lone
    # surrogate first, with the refusal it has always given.
    expected = (r"input_data is not canonically encodable"
                if field == "input_data" and name in CNS_REFUSES
                else rf"{field}\['probe'\] would not be stored as given")
    with pytest.raises(ValueError, match=expected):
        test_ledger.append_decision(_with(field, "probe", UNFAITHFUL[name]),
                                    governance_params=_params())
    assert _count() == before


@requires_pg
@pytest.mark.parametrize("field", FIELDS)
def test_negative_zero_in_every_hashed_field_is_written_and_verified_by_both(test_ledger, field):
    """Before Step 1 this row was accepted and then called tampered: the
    primary verifier reported a content hash mismatch and the twin DIVERGE."""
    import twin_custody as tc
    from test_verdict_receipts import _params, _rows
    assert test_ledger.append_decision(_with(field, "probe", -0.0), governance_params=_params())
    row = _rows("record_kind = 'governance_decision'")[-1]
    column = "decision_output" if field == "output" else field
    assert _hashed_text(row[column]["probe"]) == "0.0"
    assert test_ledger.verify_chain()["ok"]
    assert tc.deep_verify_row(row) == (True, None)
    assert tc.verify_rows(_rows()) is None


@requires_pg
def test_every_faithful_value_in_every_hashed_field_verifies_by_both(test_ledger):
    """No accepted record later fails its own integrity checks."""
    import twin_custody as tc
    from test_verdict_receipts import _params, _record, _rows
    from cns.gate import subject_digest
    input_data = dict(FAITHFUL, call_sid="FAITHFUL-1")
    assert test_ledger.append_decision(
        _record(input_data=input_data, policy_parameters=dict(FAITHFUL),
                output=dict(FAITHFUL, safe=False), ai_cost=dict(FAITHFUL)),
        governance_params=_params())
    row = _rows("record_kind = 'governance_decision'")[-1]
    assert row["subject_digest"] == subject_digest(input_data)
    assert test_ledger.verify_chain()["ok"]
    assert tc.deep_verify_row(row) == (True, None)
    assert tc.verify_rows(_rows()) is None


@requires_pg
@pytest.mark.parametrize("where,value,refused", [
    ("fields", -0.0, False),
    ("detail", -0.0, False),
    ("fields", 1e16, True),
    ("detail", "a\ud800b", True),
])
def test_observed_event_bodies_are_held_to_the_same_rule(test_ledger, where, value, refused):
    """An observed_event row hashes its body as jsonb too: before Step 1 the
    same values broke it the same way."""
    import twin_custody as tc
    from event_v1 import make_event
    from test_observed_event_layer import _events, _params, _record
    from test_verdict_receipts import _rows
    events = _events("EPJSONB")
    first = events[0]
    events[0] = make_event(
        event_id=first.event_id, episode_id=first.episode_id, domain=first.domain,
        kind=first.kind, occurred_at=first.occurred_at, observed_at=first.observed_at,
        source=first.source, provenance=first.provenance, method=first.method,
        fields=dict(first.fields, **({"probe": value} if where == "fields" else {})),
        detail={"probe": value} if where == "detail" else {})
    if refused:
        before = _count()
        with pytest.raises(ValueError, match="observed event 'EPJSONB:route'.* would not be stored"):
            test_ledger.append_decision(_record("EPJSONB", events), governance_params=_params(),
                                        observed_events=events)
        assert _count() == before
        return
    assert test_ledger.append_decision(_record("EPJSONB", events), governance_params=_params(),
                                       observed_events=events)
    assert test_ledger.verify_chain(mode="strict")["ok"]
    rows = _rows()
    assert tc.verify_rows(rows) is None
    for row in rows:
        assert tc.deep_verify_row(row) == (True, None)


# ---------------------------------------------------------------------------
# Step 2: one output, one decision, read the same way by every reader
# ---------------------------------------------------------------------------
#
# Before Step 2 the writer accepted each refused case below and stamped a
# gate record from the key order, while the conservation boundary judged the
# same output by truthiness: {"approved": "false"} was terminal_breach to the
# gate and APPROVED to the boundary; {"approved": True, "safe": False} was
# pass to both, from contradictory fields; {"safe": True} was pass to the
# gate and BLOCKED to the boundary.

# Accepted outputs and the CNS outcome each amounts to, written by hand.
DECLARED = [
    ({"approved": True}, "pass"),
    ({"approved": False}, "terminal_breach"),
    ({"safe": True}, "pass"),
    ({"safe": False}, "terminal_breach"),
    ({"approved": True, "safe": True}, "pass"),
    ({"approved": False, "safe": False}, "terminal_breach"),
    ({"risk_level": "high"}, "terminal_breach"),     # declares neither: passes nothing
]

AMBIGUOUS = [
    {"approved": True, "safe": False},
    {"approved": False, "safe": True},
    {"approved": True, "safe": "true"},
] + [{key: value} for key in ("approved", "safe")
     for value in ("true", "false", "yes", "", 1, 0, 1.0, None, [], [True], {"v": True})]


@requires_pg
@pytest.mark.parametrize("output", AMBIGUOUS, ids=repr)
def test_an_ambiguous_declaration_is_refused_before_any_row(test_ledger, output):
    from test_verdict_receipts import _params, _record
    before = _count()
    with pytest.raises(ValueError, match="Governance decision rejected: output"):
        test_ledger.append_decision(_record(output=dict(output, risk_level="high")),
                                    governance_params=_params())
    assert _count() == before


@requires_pg
@pytest.mark.parametrize("output,outcome", DECLARED, ids=repr)
def test_every_well_formed_declaration_reads_the_same_to_writer_and_both_verifiers(
        test_ledger, output, outcome):
    import twin_custody as tc
    from test_verdict_receipts import _params, _record, _rows
    assert test_ledger.append_decision(_record(output=dict(output)), governance_params=_params())
    row = _rows("record_kind = 'governance_decision'")[-1]
    assert row["decision_output"]["gate"] == {
        "name": "ivr:standard-ivr:2.0.2", "position": "omega", "outcome": outcome}
    assert test_ledger.verify_chain()["ok"]
    assert tc.deep_verify_row(row) == (True, None)


def _judgment_text(output):
    """The verdict the real conservation transformer writes for `output`."""
    from conservation_kernel import EvidenceRegistry
    from conservation.episode_source import build_episode_source
    from conservation.judgment import GovernanceJudgmentTransformer
    from conservation.transport import ConservationGateway
    from test_conservation_boundary import _episode, _Record
    record = _Record()
    record.output = output
    registry = EvidenceRegistry()
    source = build_episode_source(_episode(), registry)
    gateway = ConservationGateway(registry=registry)
    gateway.ingest_source(source)
    tx = GovernanceJudgmentTransformer.for_record(record, _episode())
    gateway.register_gem(tx.identity)
    request = tx.make_request(source)
    proposal = tx.build_proposal(request, record)
    assert gateway.submit(request, proposal).accepted
    return proposal.output_artifact.proposition_map()["p-governance-judgment"].text


@pytest.mark.parametrize("output,outcome", DECLARED, ids=repr)
def test_the_conservation_judgment_states_the_verdict_the_gate_records(output, outcome):
    expected = {"pass": "APPROVED", "terminal_breach": "BLOCKED"}[outcome]
    assert f"): {expected}. Reasoning:" in _judgment_text(output)


@pytest.mark.parametrize("output", [{"approved": "false"}, {"approved": "yes"}, {"approved": 1}],
                         ids=repr)
def test_a_truthy_non_bool_is_never_judged_approved(output):
    """Reached only by a caller bypassing the writer, which refuses these."""
    assert "): BLOCKED. Reasoning:" in _judgment_text(output)


def test_the_verifiers_keep_the_historical_reading_of_a_written_row():
    """Rows already written are read as they were stamped, approved first:
    the writer's new refusal is not applied backwards to them."""
    from canonical_fields import gate_outcome_of
    assert gate_outcome_of({"approved": True, "safe": False}) == "pass"
    assert gate_outcome_of({"approved": "true"}) == "terminal_breach"
    assert gate_outcome_of({}) == "terminal_breach"
