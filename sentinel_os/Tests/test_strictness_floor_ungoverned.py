"""Step 56: a decision recorded below its governance trigger with no governor
consulted says nothing about the epistemic mode, and only such a row.

Run: pytest Tests/test_strictness_floor_ungoverned.py -q
"""
import pytest

from governance.strictness_floor import recorded_without_governor, strictness_floor_findings
from Tests.test_strictness_floor import decision


def unreviewed(row_id, issue_count=0, trigger=1, governed=False):
    row = decision(row_id, None)
    row["output"]["governed"] = governed
    row["input_data"] = {"episode_id": f"e{row_id}", "issue_count": issue_count,
                         "governance_trigger": trigger}
    row["policy_parameters"] = {"parameters": {"governance_trigger": {"value": trigger}}}
    row["model_identity"] = None
    row["outcome_obligation"] = None
    return row


def found(rows):
    return [row_id for row_id, _, _ in strictness_floor_findings(rows)]


def test_a_below_trigger_unreviewed_approval_is_neither_reported_nor_lowers_the_floor():
    assert found([decision(1, "strict"), unreviewed(2), decision(3, "terminal")]) == [3]


@pytest.mark.parametrize("row", [
    unreviewed(2, issue_count=1, trigger=1),        # was owed governance
    unreviewed(2, issue_count=3, trigger=1),
    unreviewed(2, governed=None),                   # does not say it was not governed
    unreviewed(2, governed="false"),
    unreviewed(2, issue_count=True),
    unreviewed(2, issue_count="0"),
])
def test_any_other_row_is_held_to_the_floor(row):
    assert not recorded_without_governor(row)
    assert found([decision(1, "strict"), row]) == [2]


def test_a_row_without_its_input_is_held_to_the_floor():
    row = unreviewed(2)
    del row["input_data"]
    assert found([decision(1, "strict"), row]) == [2]


def _forged(**change):
    row = unreviewed(2, issue_count=3, trigger=99)
    row["policy_parameters"] = {"parameters": {"governance_trigger": {"value": 1}}}
    for key, value in change.items():
        row[key] = value
    return row


@pytest.mark.parametrize("row", [
    _forged(),                                              # input trigger is not the policy's
    _forged(policy_parameters=None),
    _forged(policy_parameters={"parameters": {"governance_trigger": {"value": "99"}}}),
    dict(unreviewed(2), model_identity="claude-x"),         # names a model
    dict(unreviewed(2), outcome_obligation="loan_performance@36mo"),
])
def test_a_row_whose_sealed_fields_say_a_governor_ran_is_held_to_the_floor(row):
    """Retest 6, D1: the input's own trigger was trusted, and a row naming a
    model or opening an obligation could claim it was not governed."""
    assert not recorded_without_governor(row)
    assert found([decision(1, "strict"), row]) == [2]


def _owing(obligation, capabilities=("outcome_obligation",)):
    row = unreviewed(2)
    row["policy_parameters"]["capabilities"] = list(capabilities)
    row["outcome_obligation"] = obligation
    return row


def test_step_62_a_row_may_owe_the_outcome_its_sealed_policy_declares():
    row = _owing("loan_performance@36mo")
    assert recorded_without_governor(row)
    assert found([decision(1, "strict"), row]) == []


@pytest.mark.parametrize("row", [
    _owing("loan_performance@36mo", capabilities=()),      # policy owes no outcome
    _owing("loan_performance@36mo", capabilities=("kernel",)),
    _owing("loan_performance"),                            # unreadable declaration
    _owing("loan_performance@0mo"),
    _owing(36),
    _owing(""),
])
def test_step_62_any_other_obligation_holds_the_row_to_the_floor(row):
    assert not recorded_without_governor(row)
    assert found([decision(1, "strict"), row]) == [2]


def _sealing(obligation, days):
    row = _owing(obligation)
    row["policy_parameters"]["parameters"]["outcome_horizon_days"] = {"value": days}
    return row


def test_step_65_an_obligation_with_the_sealed_horizon_is_exempt():
    assert recorded_without_governor(_sealing("loan_performance@3y", 1095))
    assert recorded_without_governor(_sealing("loan_performance@1095d", 1095))


@pytest.mark.parametrize("row", [
    _sealing("loan_performance@1s", 1095),          # retest 7, D1: horizon the policy contradicts
    _sealing("loan_performance@100y", 1095),
    _sealing("anything_else@1d", 1095),
    _sealing("loan_performance@3y", "1095"),         # sealed horizon not an int
    _sealing("loan_performance@3y", None),
    _owing("a@" + "9" * 400 + "y"),                  # retest 7, D2: overflow, held not raised
])
def test_step_65_an_obligation_the_sealed_policy_contradicts_is_held(row):
    assert not recorded_without_governor(row)
    assert found([decision(1, "strict"), row]) == [2]


def test_step_84_an_oversized_sealed_horizon_is_held_not_raised():
    """Retest 9, D1: the sealed policy's own horizon too large for a float."""
    row = _sealing("loan_performance@3y", 10 ** 400)
    assert not recorded_without_governor(row)
    assert found([decision(1, "strict"), row]) == [2]
