"""Round 6, R6-1 and R6-2 (Step 47): the not-current flag reads the lens in force.

The flag is set on a decision when an approval under the lens in force,
recorded after the last commitment's last_row_id, is not in the bar that
commitment holds. An approval under another lens of the counterparty neither
sets it nor hides it.
"""
import bar_proofs as bpf
import precedent_transparency as pt
from governance.ledger_postgres import GovernanceDecisionRecord
from Tests.test_bar_signer import IDENTITY, PROFILE, ROSTER, _decide, _signer, ledger  # noqa: F401  (fixture)
from Tests.test_floor_policy import marked_ledger  # noqa: F401  (fixture)

V2 = "binding_precedent:acme/precedent:2.0"
REASONS_PROFILE = dict(PROFILE, bar_moving_reasons=["policy_bar_lowered"])


def _decide_recorded(ledger, n, bands, outcome, status, reason, binding):  # noqa: F811  (the imported fixture)
    """A decision whose row records the given status, reason and binding as
    they are, the way a row written by an older rule would."""
    record = GovernanceDecisionRecord(
        action_type="governance_decision", node="mortgage", cassette_version="mortgage:t:1",
        input_data={"episode_id": f"E{n}"}, policy_parameters={"governance_trigger": 1},
        reasoning="test", output={"approved": outcome == "favourable", "live_lenses": {IDENTITY: {
            "bands": bands, "outcome": outcome, "binding": binding, "status": status,
            "reason": reason}}})
    ledger.append_decision(record)
    return ledger.get_decisions(limit=1)[0]


def test_an_approval_under_the_lens_in_force_after_the_last_commitment_flags_a_refusal(ledger, tmp_path):  # noqa: F811  (the imported fixture)
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    refused = _decide(ledger, 2, {"x": 2, "y": 0}, "adverse")
    assert refused["output"]["bar_not_current"] == ["acme"]


def test_an_approval_under_another_lens_neither_flags_nor_hides(ledger, tmp_path):  # noqa: F811  (the imported fixture)
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable", identity=V2)
    refused = _decide(ledger, 2, {"x": 2, "y": 0}, "adverse")
    assert "bar_not_current" not in refused["output"]


def test_a_commitment_after_the_approval_clears_the_flag(ledger, tmp_path):  # noqa: F811  (the imported fixture)
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    signer.commit(IDENTITY)
    refused = _decide(ledger, 2, {"x": 2, "y": 0}, "adverse")
    assert "bar_not_current" not in refused["output"]


def test_a_bar_moving_exception_flags_even_when_its_row_records_no_binding(ledger, tmp_path):  # noqa: F811  (the imported fixture)
    signer = _signer(ledger, tmp_path, profile=REASONS_PROFILE)
    signer.commit(IDENTITY, ROSTER)
    _decide_recorded(ledger, 1, {"x": 1, "y": 1}, "favourable",
                     "exception_acknowledged", "policy_bar_lowered", binding=False)
    refused = _decide(ledger, 2, {"x": 2, "y": 0}, "adverse")
    assert refused["output"]["bar_not_current"] == ["acme"]


def test_an_exception_for_another_reason_neither_flags_nor_hides_though_recorded_as_binding(ledger, tmp_path):  # noqa: F811  (the imported fixture)
    signer = _signer(ledger, tmp_path, profile=REASONS_PROFILE)
    signer.commit(IDENTITY, ROSTER)
    _decide_recorded(ledger, 1, {"x": 1, "y": 1}, "favourable",
                     "exception_acknowledged", "policy_other", binding=True)
    refused = _decide(ledger, 2, {"x": 2, "y": 0}, "adverse")
    assert "bar_not_current" not in refused["output"]


def test_the_grid_signs_the_bar_moving_reasons_only_when_there_are_some():
    grid = pt.grid_of(REASONS_PROFILE)
    assert grid["bar_moving_reasons"] == ["policy_bar_lowered"]
    assert "bar_moving_reasons" not in pt.grid_of(PROFILE)
    assert bpf.grid_problem(grid) is None
    assert bpf.grid_problem(dict(grid, bar_moving_reasons=["b", "a"])) == \
        "the grid's bar-moving reasons are not a sorted, distinct list of names"
    assert bpf.grid_problem(dict(grid, bar_moving_reasons=[])) == \
        "the grid's bar-moving reasons are not a sorted, distinct list of names"
