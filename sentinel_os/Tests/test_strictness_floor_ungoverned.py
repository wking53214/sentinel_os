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
