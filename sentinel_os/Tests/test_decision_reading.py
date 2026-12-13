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
