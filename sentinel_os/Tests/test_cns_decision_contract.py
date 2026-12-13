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
