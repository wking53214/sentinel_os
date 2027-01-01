"""The strictness floor reads a decision the way its CNS gate record does,
for decisions written from this change on, and reads every older row as it
always has.

Delivery record: docs/delivery-records/APPLY_decision_reading.md. Each
section names the step it holds. Expected values are written out by hand.
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_governance_harness_stress import requires_pg  # noqa: E402


# ---------------------------------------------------------------------------
# Step 1: the writer marks the decisions it writes from now on
# ---------------------------------------------------------------------------

@requires_pg
@pytest.mark.parametrize("output", [{"approved": True}, {"safe": False}, {"risk_level": "high"}],
                         ids=repr)
def test_every_new_decision_is_marked_and_still_verifies(test_ledger, output):
    import twin_custody as tc
    from test_verdict_receipts import _params, _record, _rows
    assert test_ledger.append_decision(_record(output=dict(output)), governance_params=_params())
    row = _rows("record_kind = 'governance_decision'")[-1]
    assert row["decision_output"]["decision_reading"] == "cns_gate"
    assert test_ledger.verify_chain()["ok"]
    assert tc.deep_verify_row(row) == (True, None)
    assert tc.verify_rows(_rows()) is None


@requires_pg
@pytest.mark.parametrize("value", ["cns_gate", "legacy", None])
def test_a_caller_cannot_supply_the_mark(test_ledger, value):
    """The ledger, not the caller, says how a row is read."""
    from test_verdict_receipts import _params, _record
    with pytest.raises(ValueError, match="already carries a 'decision_reading' entry"):
        test_ledger.append_decision(_record(output={"safe": False, "decision_reading": value}),
                                    governance_params=_params())


# ---------------------------------------------------------------------------
# Step 2: the strictness floor reads a marked decision by its gate outcome
# ---------------------------------------------------------------------------
#
# Before Step 2 the floor counted a decision as a refusal only when
# output["approved"] is False. A decision that refused under "safe" alone, or
# declared neither key, was read as an approval naming no mode and reported
# DOWNGRADED, although its gate record says terminal_breach.

STRICT = {"status": "pass", "terminal_gate": None, "gates": [], "mode": "strict"}
MARK = {"decision_reading": "cns_gate"}


def _row(row_id, output):
    return {"id": row_id, "record_kind": "governance_decision", "node": "mortgage",
            "authorized_by": None, "output": output}


def _reported(output):
    """Whether a decision naming no mode, after one sealed under strict, is
    reported by the floor."""
    from governance.strictness_floor import strictness_floor_findings
    rows = [_row(1, {"approved": True, "reasoning_integrity": STRICT}), _row(2, output)]
    return [row_id for row_id, _, _ in strictness_floor_findings(rows)] == [2]


# (output, reported when written before the mark, reported when marked), by hand.
READINGS = [
    ({"approved": True}, True, True),
    ({"approved": False}, False, False),
    ({"safe": True}, True, True),
    ({"safe": False}, True, False),           # the case this step closes
    ({"risk_level": "high"}, True, False),    # declares neither: passes nothing
    ({"approved": False, "safe": False}, False, False),
    ({"approved": "false"}, True, True),      # unmarked only; the writer refuses it now
]


@pytest.mark.parametrize("output,before,marked", READINGS, ids=repr)
def test_the_floor_reads_a_marked_decision_by_its_gate_and_an_older_one_as_before(
        output, before, marked):
    assert _reported(dict(output)) is before
    if output == {"approved": "false"}:
        return
    assert _reported(dict(output, **MARK)) is marked


def test_a_mark_with_any_other_value_is_read_as_an_older_row():
    assert _reported({"safe": False, "decision_reading": "something-else"}) is True


@requires_pg
def test_primary_and_witness_agree_on_a_chain_of_older_and_marked_decisions(test_ledger):
    """Older rows keep their report; a marked refusal under "safe" is not
    reported. Both readers of the floor give the same answer."""
    import witness_checks
    from test_cns_decision_hardening import _insert_raw
    from test_verdict_receipts import _params, _record, _rows
    _insert_raw({"approved": True, "reasoning_integrity": STRICT})
    old_refusal = _insert_raw({"safe": False})
    assert test_ledger.append_decision(
        _record(output={"approved": True, "reasoning_integrity": STRICT}),
        governance_params=_params())
    assert test_ledger.append_decision(_record(output={"safe": False}), governance_params=_params())
    new_refusal = _rows("record_kind = 'governance_decision'")[-1]["id"]
    result = test_ledger.verify_chain(mode="audit")
    assert result["ok"], result["violations"]
    assert [entry.split(":")[0] for entry in result["downgraded"]] == [f"Entry {old_refusal}"]
    witness = witness_checks.floor_findings(_rows())["strictness"]
    assert [row_id for row_id, _ in witness["reported"]] == [old_refusal]
    assert new_refusal not in [row_id for row_id, _ in witness["reported"]]


# ---------------------------------------------------------------------------
# Verifier follow-up: the verifiers hold a marked row to the writer's rule
# ---------------------------------------------------------------------------
#
# The writer refuses a contradictory or non-boolean declaration before it marks
# a decision. Neither verifier checked it, so a marked row forged with one and
# rehashed verified as genuine.

def _forge(output, input_data):
    """A bound decision row written by SQL, correctly hashed, linked, bound
    and gate-stamped, by someone who can rewrite every byte."""
    from canonical_fields import gate_record
    from cns.gate import subject_digest
    from test_cns_decision_hardening import _insert_raw
    stamped = dict(output, gate=gate_record(output, "ivr:standard-ivr:2.0.2"))
    return _insert_raw(stamped, input_data=input_data, subject_digest=subject_digest(input_data))


@requires_pg
@pytest.mark.parametrize("output", [
    {"approved": True, "safe": False},
    {"approved": False, "safe": True},
    {"approved": "false"},
    {"safe": 1},
], ids=repr)
def test_a_forged_marked_row_with_an_ambiguous_declaration_fails_both_verifiers(
        test_ledger, output):
    import twin_custody as tc
    from test_verdict_receipts import _params, _record, _rows
    assert test_ledger.append_decision(_record(), governance_params=_params())
    forged = _forge(dict(output, **MARK), {"call_sid": "FORGED-AMBIG", "score": 0.5})
    result = test_ledger.verify_chain(mode="audit")
    assert not result["ok"]
    assert any(v.startswith(f"Entry {forged}: TRANSPLANTED: a decision marked as")
               for v in result["violations"]), result["violations"]
    finding = tc.verify_rows(_rows())
    assert finding is not None and finding[:2] == (forged, "TRANSPLANTED"), finding


@requires_pg
def test_an_unmarked_bound_row_keeps_its_historical_reading(test_ledger):
    """Bound rows written before the mark may hold both keys. They verify as
    they always have."""
    import twin_custody as tc
    from test_verdict_receipts import _rows
    _forge({"approved": True, "safe": False}, {"call_sid": "OLD-AMBIG", "score": 0.5})
    assert test_ledger.verify_chain()["ok"]
    assert tc.verify_rows(_rows()) is None
