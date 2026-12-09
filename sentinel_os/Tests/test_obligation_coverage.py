"""Step 76: verify_chain names a decision whose sealed policy enables
outcome obligations but which records none (known limit 13 of
APPLY_precedent_watch_only.md). A report under "unobligated", never a
violation.

Run: pytest Tests/test_obligation_coverage.py -q
"""
from cassette_capabilities import CAPABILITY_OUTCOME_OBLIGATION
from governance.obligation_coverage import UNOBLIGATED, unobligated_findings
from Tests.test_binding_precedent_first_light import _chain
from Tests.test_precedent_records_every_decision import _harness, _submit, roster  # noqa: F401

_ENABLED = {"capabilities": [CAPABILITY_OUTCOME_OBLIGATION]}


def _row(row_id, obligation, policy=_ENABLED, kind="governance_decision"):
    return {"id": row_id, "record_kind": kind, "policy_parameters": policy,
            "outcome_obligation": obligation}


def test_only_an_enabled_decision_with_no_obligation_is_named():
    rows = [_row(1, "loan_performance@3y"),
            _row(2, None),
            _row(3, None, policy={"capabilities": []}),
            _row(4, None, policy=None),
            _row(5, None, kind="observed_event")]
    assert [row_id for row_id, _ in unobligated_findings(rows)] == [2]


def test_the_ledger_reports_an_unobligated_decision_without_failing(test_ledger, roster):  # noqa: F811
    harness, _ = _harness(test_ledger, roster)
    try:
        _submit(harness, "C-1", 700, 0.40, 0.85, "approved")
        assert harness.ledger.verify_chain()["unobligated"] == []
        harness._outcome_obligation_declaration = lambda: None
        _submit(harness, "C-2", 710, 0.38, 0.80, "approved")
        report = harness.ledger.verify_chain()
        assert report["ok"] is True and report["violations"] == []
        [named] = report["unobligated"]
        [missing] = [r for r in _chain() if r["record_kind"] == "governance_decision"
                     and r["outcome_obligation"] is None]
        assert named.startswith(f"Entry {missing['id']}: {UNOBLIGATED} (")
    finally:
        harness.shutdown()
