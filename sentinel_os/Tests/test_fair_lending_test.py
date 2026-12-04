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


# ---------------------------------------------------------------------------
# Step 2: the three screens and the report body
# ---------------------------------------------------------------------------

HEADER = ["loan_number", "decision", "property_zip", "property_county_fips",
          "adverse_action_reason", "applicant_race_ethnicity", "credit_score"]
SPECIFIC = "DTI of 52% exceeds the 45% program limit"
GENERIC = "does not meet our credit standards"


def _population(group_a_approved, group_b_approved, n=40,
                zip_a="11111", zip_b="22222", county_b="13121", reason=SPECIFIC):
    """n applicants in each of two groups and two ZIPs; group A lives in
    zip_a, group B in zip_b, so a group gap is also a ZIP gap. Both share
    county 13121 unless county_b says otherwise."""
    rows = []
    for label, approved, zip_code, county in (("Group A", group_a_approved, zip_a, "13121"),
                                              ("Group B", group_b_approved, zip_b, county_b)):
        for i in range(n):
            ok = i < approved
            rows.append([f"{label[-1]}{i}", "approved" if ok else "denied", zip_code,
                         county, "" if ok else reason, label, "650"])
    return _csv(HEADER, rows)


def _run(data):
    export = flt.load_decision_export(data, "x.csv")
    return flt.run_fair_lending_test(export, "0" * 64, "2026-12-04T00:00:00+00:00")


def test_group_gap_below_four_fifths_flags_and_cites_fair_housing_act():
    body = _run(_population(36, 20))
    screen = body["screens"]["approval_rate_by_group"]
    assert screen["status"] == flt.STATUS_FLAG
    assert screen["provenance"] == flt.PROVENANCE_ATTESTED
    flagged = [f for f in screen["findings"]
               if f["classification"] == "four_fifths_adverse_impact"]
    assert [f["evidence"]["group"] for f in flagged] == ["group b"]
    assert all("Fair Housing Act" in f["regulation"] for f in screen["findings"])
    rates = {g["group"]: g["approval_rate"] for g in screen["groups"]}
    assert rates == {"group a": 0.9, "group b": 0.5}


def test_equal_rates_pass():
    body = _run(_population(30, 30, county_b="13089"))
    assert body["screens"]["approval_rate_by_group"]["status"] == flt.STATUS_PASS
    geo = body["screens"]["approval_rate_by_geography"]
    assert geo["status"] == flt.STATUS_PASS
    assert geo["tiers"]["zip"]["status"] == geo["tiers"]["county"]["status"] == flt.STATUS_PASS


def test_one_county_cannot_be_compared_and_the_screen_says_so():
    geo = _run(_population(30, 30))["screens"]["approval_rate_by_geography"]
    assert geo["tiers"]["zip"]["status"] == flt.STATUS_PASS
    assert geo["tiers"]["county"]["status"] == flt.STATUS_INDETERMINATE
    assert geo["status"] == flt.STATUS_INDETERMINATE


def test_too_few_decisions_is_indeterminate_never_pass():
    body = _run(_population(5, 5, n=10))
    assert body["screens"]["approval_rate_by_group"]["status"] == flt.STATUS_INDETERMINATE
    geo = body["screens"]["approval_rate_by_geography"]
    assert geo["status"] == flt.STATUS_INDETERMINATE
    assert geo["tiers"]["zip"]["status"] == geo["tiers"]["county"]["status"] == flt.STATUS_INDETERMINATE


def test_geography_gap_flags_at_zip_tier():
    body = _run(_population(36, 20))
    screen = body["screens"]["approval_rate_by_geography"]
    assert screen["status"] == flt.STATUS_FLAG
    zip_flags = [f for f in screen["findings"]
                 if f["classification"] == "four_fifths_adverse_impact"
                 and f["evidence"]["tier"] == "zip"]
    assert [f["evidence"]["group"] for f in zip_flags] == ["22222"]
    assert screen["tiers"]["zip"]["groups_compared"] == 2
    # One county only: nothing to compare at that tier, said out loud.
    assert any(f["classification"] == "indeterminate_insufficient_group_coverage"
               and f["evidence"]["tier"] == "county" for f in screen["findings"])


def test_no_group_column_is_not_evaluated_and_says_what_would_close_it():
    data = _csv(["loan_number", "decision"], [[f"L{i}", "approved"] for i in range(40)])
    screen = _run(data)["screens"]["approval_rate_by_group"]
    assert screen["status"] == flt.STATUS_NOT_EVALUATED
    assert "applicant_race_ethnicity" in screen["what_would_close_it"]


def test_specific_denial_reasons_pass_generic_and_missing_flag():
    body = _run(_population(36, 20))
    assert body["screens"]["denial_reason_specificity"]["status"] == flt.STATUS_PASS

    body = _run(_population(36, 20, reason=GENERIC))
    screen = body["screens"]["denial_reason_specificity"]
    assert screen["status"] == flt.STATUS_FLAG
    assert screen["denials_screened"] == 24
    assert screen["denials_flagged"] == 24
    assert screen["findings_by_classification"] == {"generic": 24}
    assert all("1002.9" in f["regulation"] for f in screen["findings"])

    body = _run(_population(36, 20, reason=""))
    screen = body["screens"]["denial_reason_specificity"]
    assert screen["findings_by_classification"] == {"missing": 24}


def test_report_body_names_the_file_states_footing_and_disclaimer():
    body = _run(_population(36, 20))
    assert body["report_kind"] == flt.REPORT_KIND
    assert body["input"]["sha256"] == "0" * 64
    assert body["input"]["rows_used"] == 80
    assert body["input"]["approvals"] == 56
    assert body["input"]["denials"] == 24
    assert body["legal_footing"]["as_of"] == flt.LEGAL_FOOTING_AS_OF
    assert "not a legal determination" in body["disclaimer"]
    assert body["not_evaluated"]
    assert body["overall_status"] == flt.STATUS_FLAG


def test_overall_status_is_the_worst_screen_status():
    data = _csv(["loan_number", "decision", "adverse_action_reason"],
                [[f"L{i}", "denied", SPECIFIC] for i in range(3)])
    body = _run(data)
    assert body["screen_status"]["denial_reason_specificity"] == flt.STATUS_PASS
    assert body["overall_status"] == flt.STATUS_NOT_EVALUATED


def test_same_input_same_body():
    data = _population(36, 20)
    assert _run(data) == _run(data)


# ---------------------------------------------------------------------------
# Step 3: seal, verify, render
# ---------------------------------------------------------------------------

KEY = b"test-only-report-key-not-for-production"


def _body():
    return _run(_population(36, 20, reason=GENERIC))


def test_signed_report_verifies_and_names_its_key():
    report = flt.seal_report(_body(), KEY)
    seal = report["seal"]
    assert seal["signed"] is True
    assert seal["algorithm"] == "HMAC-SHA256"
    assert len(seal["body_sha256"]) == 64   # full digest, never truncated
    assert len(seal["tag"]) == 64
    assert flt.verify_report(report, [KEY])["status"] == flt.VERIFY_OK


def test_any_change_to_the_body_is_caught():
    report = flt.seal_report(_body(), KEY)
    report["screens"]["approval_rate_by_group"]["status"] = flt.STATUS_PASS
    assert flt.verify_report(report, [KEY])["status"] == flt.VERIFY_ALTERED


def test_recomputed_digest_without_the_key_is_caught():
    report = flt.seal_report(_body(), KEY)
    report["overall_status"] = flt.STATUS_PASS
    body = {k: v for k, v in report.items() if k != "seal"}
    import hashlib
    report["seal"]["body_sha256"] = hashlib.sha256(flt.canonical_body_bytes(body)).hexdigest()
    assert flt.verify_report(report, [KEY])["status"] == flt.VERIFY_ALTERED


def test_wrong_key_is_unknown_not_ok():
    report = flt.seal_report(_body(), KEY)
    assert flt.verify_report(report, [b"some-other-key"])["status"] == flt.VERIFY_UNKNOWN_KEY


def test_unsigned_report_says_so_everywhere():
    report = flt.seal_report(_body(), None)
    assert report["seal"]["signed"] is False
    assert report["seal"]["tag"] is None
    assert "UNSIGNED" in report["seal"]["meaning"]
    assert flt.verify_report(report, [KEY])["status"] == flt.VERIFY_UNSIGNED_INTACT
    assert "**UNSIGNED.**" in flt.render_markdown(report)


def test_report_without_a_seal_is_reported_as_such():
    assert flt.verify_report(_body(), [KEY])["status"] == flt.VERIFY_NO_SEAL


def test_sealing_twice_is_refused():
    with pytest.raises(ValueError):
        flt.seal_report(flt.seal_report(_body(), None), None)


def test_no_default_key(monkeypatch):
    monkeypatch.delenv(flt.ENV_REPORT_KEY, raising=False)
    monkeypatch.delenv(flt.ENV_REPORT_KEY_FILE, raising=False)
    assert flt.report_signing_key() is None


def test_key_from_env_and_from_file(monkeypatch, tmp_path):
    monkeypatch.setenv(flt.ENV_REPORT_KEY, "abc")
    assert flt.report_signing_key() == b"abc"
    monkeypatch.delenv(flt.ENV_REPORT_KEY)
    key_file = tmp_path / "k"
    key_file.write_text("  from-file  \n")
    monkeypatch.setenv(flt.ENV_REPORT_KEY_FILE, str(key_file))
    assert flt.report_signing_key() == b"from-file"


@pytest.mark.parametrize("contents", [None, ""])
def test_broken_key_file_fails_loud(monkeypatch, tmp_path, contents):
    monkeypatch.delenv(flt.ENV_REPORT_KEY, raising=False)
    path = tmp_path / "k"
    if contents is not None:
        path.write_text(contents)
    monkeypatch.setenv(flt.ENV_REPORT_KEY_FILE, str(path))
    with pytest.raises(RuntimeError):
        flt.report_signing_key()


def test_markdown_shows_flags_footing_and_disclaimer():
    md = flt.render_markdown(flt.seal_report(_body(), KEY))
    assert "**Sealed and signed**" in md
    assert "`group b` approval rate 50.0%" in md
    assert "Fair Housing Act" in md
    assert "1002.9" in md
    assert "generic: 24" in md
    assert "not a legal determination" in md
    assert "\u2014" not in md  # no em dash


def test_markdown_for_a_file_with_nothing_to_compare():
    data = _csv(["loan_number", "decision"], [[f"L{i}", "approved"] for i in range(3)])
    md = flt.render_markdown(flt.seal_report(_run(data), None))
    assert md.count("NOT EVALUATED") >= 3
    assert "What would close it" in md


# ---------------------------------------------------------------------------
# Step 4: command line
# ---------------------------------------------------------------------------

def test_cli_writes_json_and_markdown_and_never_overwrites(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(flt.ENV_REPORT_KEY, KEY.decode())
    export = tmp_path / "decisions.csv"
    export.write_bytes(_population(36, 20))
    prefix = str(tmp_path / "out_v1")
    assert flt.main([str(export), "--out-prefix", prefix]) == 0
    assert (tmp_path / "out_v1.json").exists() and (tmp_path / "out_v1.md").exists()
    assert "overall: flag" in capsys.readouterr().out
    assert flt.main([str(export), "--out-prefix", prefix]) == 1   # refuses to overwrite
    assert flt.main(["--verify", prefix + ".json"]) == 0


def test_cli_verify_catches_an_edited_report(tmp_path, monkeypatch):
    import json
    monkeypatch.setenv(flt.ENV_REPORT_KEY, KEY.decode())
    export = tmp_path / "decisions.csv"
    export.write_bytes(_population(36, 20))
    prefix = str(tmp_path / "r")
    flt.main([str(export), "--out-prefix", prefix])
    report = json.loads((tmp_path / "r.json").read_text())
    report["overall_status"] = "pass"
    (tmp_path / "r.json").write_text(json.dumps(report))
    assert flt.main(["--verify", prefix + ".json"]) == 1


def test_cli_require_signature_refuses_without_a_key(tmp_path, monkeypatch):
    monkeypatch.delenv(flt.ENV_REPORT_KEY, raising=False)
    monkeypatch.delenv(flt.ENV_REPORT_KEY_FILE, raising=False)
    export = tmp_path / "decisions.csv"
    export.write_bytes(_population(36, 20))
    assert flt.main([str(export), "--require-signature",
                     "--out-prefix", str(tmp_path / "x")]) == 1
    assert not (tmp_path / "x.json").exists()


def test_report_names_the_exact_file_bytes(tmp_path):
    import hashlib
    export = tmp_path / "decisions.csv"
    data = _population(36, 20)
    export.write_bytes(data)
    report = flt.run_file(str(export), None, generated_at="2026-12-04T00:00:00+00:00")
    assert report["input"]["sha256"] == hashlib.sha256(data).hexdigest()
    assert report["input"]["source_name"] == "decisions.csv"
