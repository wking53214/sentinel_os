"""Step 57: with the watch-only precedent lens inserted, a decision below the
governance trigger is recorded too, marked as not governed, so a full
approval joins the casebook.

Run: pytest Tests/test_precedent_records_every_decision.py -q
"""
import pytest

import precedent_rulebook as pr
from cassettes.mortgage_cassette import MortgageCassette
from governance_harness import UNGOVERNED_REASONING, GovernanceHarness
from regulatory_cassettes import binding_precedent as bp
from sentinel_worker import _payload_to_episode, _regulatory_deck_from_env
from Tests.test_binding_precedent_first_light import _chain
from Tests.test_worker_precedent_watch_only import PG_CONFIG, REASON, RULEBOOK
from witness_checks import check_rows


@pytest.fixture
def roster(tmp_path):
    path = str(tmp_path / "roster.json")
    for i in (1, 2):
        pr.keygen(f"placeholder_reviewer_{i}", path, str(tmp_path / f"r{i}.key"))
    return path


class ModedDecider:
    """Approves, with a reasoning verdict judged under the strict mode."""

    def safety_check(self, action, details):
        return {"safe": True, "reasoning": "stub", "model_identity": "stub", "cost": None,
                "reasoning_integrity": {"status": "pass", "terminal_gate": None,
                                        "gates": [], "mode": "strict"}}


def _harness(test_ledger, roster, precedent=True, reg_b=None):
    harness = GovernanceHarness(PG_CONFIG, MortgageCassette())
    harness.decider = ModedDecider()
    spec = pr.load_spec(RULEBOOK, roster) if precedent else None
    harness.regulatory_deck = _regulatory_deck_from_env(
        harness.ledger, reg_b, "mortgage", precedent_spec=spec)
    return harness, spec


def _submit(harness, eid, score, dti, ltv, outcome, granted=300000.0):
    payload = {"episode_id": eid,
               "requested": {"outcome": "approved", "amount": 300000.0},
               "actual": {"outcome": outcome, "amount": granted},
               "outcome_reasons": [REASON],
               "attributes": {"credit_score": score, "dti_ratio": dti, "ltv_ratio": ltv}}
    episode, issue_count = _payload_to_episode(harness.cassette, payload)
    return harness.process(episode, issue_count), issue_count


def test_a_full_approval_is_recorded_as_not_governed_and_becomes_precedent(test_ledger, roster):
    harness, spec = _harness(test_ledger, roster)
    try:
        result, issue_count = _submit(harness, "A-1", 700, 0.40, 0.85, "approved")
        assert issue_count == 0 and result["governed"] is False
        assert result["decision_recorded"] is True
        [row] = harness.ledger.get_decisions(limit=10)
        assert row["output"]["governed"] is False and row["output"]["approved"] is True
        [stored] = [r for r in _chain() if r["record_kind"] == "governance_decision"]
        assert stored["reason"] == UNGOVERNED_REASONING
        assert stored["model_identity"] is None and stored["outcome_obligation"] == "loan_performance@3y"
        lens = pr.build_lens(spec, harness.ledger)
        entry = bp.entry_of_row(row, lens.identity)
        assert entry["status"] == bp.STATUS_CONSISTENT and entry["binding"] is True

        # A denial at least as strong as that approval is now held to it,
        # not only to the baseline.
        denied, _ = _submit(harness, "A-2", 720, 0.35, 0.80, "denied")
        [finding] = [f for f in denied["regulatory_findings"] if f["check"] == bp.CHECK_NAME]
        assert finding["classification"] == "precedent_break_unexplained"
        assert [p for p in finding["evidence"]["against"]
                if not p.startswith(bp.BASELINE_PREFIX)] == [row["current_hash"]]
    finally:
        harness.shutdown()


def test_unreviewed_rows_raise_no_floor_finding_and_the_witness_replays_them(test_ledger, roster):
    harness, spec = _harness(test_ledger, roster)
    try:
        _submit(harness, "B-1", 600, 0.48, 0.99, "denied")         # governed, strict mode
        _submit(harness, "B-2", 700, 0.40, 0.85, "approved")       # recorded, not governed
        _submit(harness, "B-3", 610, 0.47, 0.98, "denied")         # governed, strict mode
        chain = harness.ledger.verify_chain()
        assert chain["ok"] and chain["downgraded"] == [] and chain["unscreened"] == []
        result = check_rows(_chain(), [spec])
        assert result["ok"], result["reasons"]
        assert result["floors"]["strictness"]["reported"] == []
    finally:
        harness.shutdown()


@pytest.mark.parametrize("reg_b, precedent", [("cfpb_reg_b", False), (None, False)])
def test_without_the_precedent_lens_a_full_approval_is_not_recorded(
        test_ledger, roster, reg_b, precedent):
    if reg_b is None and not precedent:
        harness = GovernanceHarness(PG_CONFIG, MortgageCassette())
        harness.decider = ModedDecider()
    else:
        harness, _ = _harness(test_ledger, roster, precedent=precedent, reg_b=reg_b)
    try:
        result, _ = _submit(harness, "C-1", 700, 0.40, 0.85, "approved")
        assert "decision_recorded" not in result
        assert harness.ledger.get_decisions(limit=10) == []
    finally:
        harness.shutdown()


def test_step_63_every_recorded_approval_opens_the_36_month_obligation(test_ledger, roster):
    """Owner decision: track every approval, governed or not."""
    from outcome_v1 import derive_open_obligations
    harness, _ = _harness(test_ledger, roster)
    try:
        _submit(harness, "C-1", 700, 0.40, 0.85, "approved")       # recorded, not governed
        _submit(harness, "C-2", 600, 0.48, 0.99, "denied")         # governed
        decisions = [r for r in _chain() if r["record_kind"] == "governance_decision"]
        assert len(decisions) == 2
        owed = derive_open_obligations(
            [dict(r, timestamp=r["timestamp"].timestamp()) for r in decisions])
        assert sorted(o.decision_hash for o in owed) == sorted(r["current_hash"] for r in decisions)
        assert {o.obligation_kind for o in owed} == {"loan_performance"}
        assert harness.ledger.verify_chain()["ok"]
    finally:
        harness.shutdown()
