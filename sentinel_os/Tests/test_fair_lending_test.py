"""
test_fair_lending_test -- proof suite for fair_lending_test.py, the
standalone fair lending test over a lender decision export.

Pure logic: no ledger, no twin, no database, no network. Every test
builds its export in memory.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import fair_lending_test as flt


def _csv(header, rows):
    lines = [",".join(header)]
    for row in rows:
        lines.append(",".join(f'"{c}"' if "," in str(c) else str(c) for c in row))
    return ("\n".join(lines) + "\n").encode("utf-8")


# ---------------------------------------------------------------------------
# Step 1: legal footing and the column contract
# ---------------------------------------------------------------------------

def test_approval_rate_screens_cite_fair_housing_act_not_regulation_b():
    reg = flt.FAIR_HOUSING_SCREEN_PROFILE.regulation
    assert "Fair Housing Act" in reg
    assert "42 U.S.C. 3605" in reg
    assert "Inclusive Communities" in reg
    assert "Regulation B" not in reg
    assert "1002" not in reg


def test_denial_reason_screen_still_cites_regulation_b_1002_9():
    assert "1002.9" in flt.LEGAL_FOOTING["denial_reason_screen"]


def test_legal_footing_is_dated_and_names_what_it_does_not_rely_on():
    assert flt.LEGAL_FOOTING["as_of"] == flt.LEGAL_FOOTING_AS_OF
    joined = " ".join(flt.LEGAL_FOOTING["not_relied_on"])
    assert "Regulation B" in joined
    assert "100.500" in joined
    assert "counsel" in flt.LEGAL_FOOTING["verify"]


def test_loads_rows_and_maps_words_and_hmda_codes():
    data = _csv(["loan_number", "decision", "property_zip", "property_county_fips",
                 "adverse_action_reason", "applicant_race_ethnicity", "credit_score"],
                [["L1", "approved", "30301", "13121", "", "White", "700"],
                 ["L2", "Denied", "30301-1234", "1121", "DTI of 52% exceeds 45% limit; LTV too high",
                  "Black or African American", "610"],
                 ["L3", "1", "", "", "", "", ""],
                 ["L4", "7", "", "", "", "", ""]])
    export = flt.load_decision_export(data, "x.csv")
    assert export.rows_read == 4
    by_id = {r.subject_id: r for r in export.rows}
    assert by_id["L1"].favorable is True
    assert by_id["L2"].favorable is False
    assert by_id["L3"].favorable is True    # HMDA 1 = originated
    assert by_id["L4"].favorable is False   # HMDA 7 = preapproval denied
    assert by_id["L2"].zip_code == "30301"
    assert by_id["L2"].county_fips == "01121"  # leading zero restored
    assert by_id["L2"].reasons == ("DTI of 52% exceeds 45% limit", "LTV too high")
    assert by_id["L2"].group == "black or african american"
    assert by_id["L3"].group is None


def test_group_column_never_feeds_the_reason_screen_inputs():
    data = _csv(["loan_number", "decision", "applicant_race_ethnicity", "credit_score"],
                [["L1", "denied", "Asian", "580"]])
    row = flt.load_decision_export(data, "x.csv").rows[0]
    assert "applicant_race_ethnicity" not in row.inputs
    assert row.inputs["credit_score"] == "580"


def test_unusable_rows_are_listed_with_a_reason_never_dropped_silently():
    data = _csv(["loan_number", "decision"],
                [["L1", "approved"], ["", "denied"], ["L1", "denied"],
                 ["L2", "withdrawn"], ["L3", "4"]])
    export = flt.load_decision_export(data, "x.csv")
    assert [r.subject_id for r in export.rows] == ["L1"]
    reasons = [s["reason"] for s in export.skipped]
    assert reasons[0] == "blank id"
    assert reasons[1].startswith("duplicate id")
    assert "not an approval or a denial" in reasons[2]
    assert "not an approval or a denial" in reasons[3]
    assert export.rows_read == 5


def test_no_answer_self_reports_count_as_no_group():
    data = _csv(["loan_number", "decision", "applicant_race_ethnicity"],
                [["L1", "approved", "Information not provided by applicant in mail"],
                 ["L2", "approved", "Not applicable"]])
    rows = flt.load_decision_export(data, "x.csv").rows
    assert all(r.group is None for r in rows)


@pytest.mark.parametrize("header", [["decision"], ["loan_number", "amount"]])
def test_file_without_id_or_decision_column_is_refused(header):
    with pytest.raises(ValueError):
        flt.load_decision_export(_csv(header, [["x"] * len(header)]), "x.csv")
