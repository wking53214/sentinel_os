"""Round 6, R6-7 (Step 52): a malformed decision row is a refusal, never a crash.

The twin reads its own replica of the decision rows and the signer reads the
ledger's. A row that lacks the bands of a lens it screened cannot be read into
a bar. The twin then refuses to countersign and the signer refuses to commit,
both with a reason, and neither raises a bare KeyError.
"""
import copy

import pytest

from bar_witness import BarWitness, WitnessRefusal
from Tests.test_bar_signer import IDENTITY, PROFILE, ROSTER, TWIN_PRIV, _decide, _signer, ledger  # noqa: F401  (fixture)
from Tests.test_floor_policy import marked_ledger  # noqa: F401  (fixture)


def _without_bands(row):
    """The row with the bands of its lens entry removed."""
    bad = copy.deepcopy(row)
    for key in ("output", "decision_output"):
        if isinstance(bad.get(key), dict) and "live_lenses" in bad[key]:
            bad[key]["live_lenses"][IDENTITY].pop("bands", None)
    return bad


def _opening(bundle, seq):
    return [[o["bit"], o["salt"]] for o in bundle["openings"][seq]]


def test_a_twin_whose_replica_row_has_no_bands_refuses_instead_of_crashing(ledger, tmp_path):  # noqa: F811  (the imported fixture)
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    twin = BarWitness("acme", signer.public_key, TWIN_PRIV, str(tmp_path / "bad-twin"), ROSTER,
                      IDENTITY, lambda: [_without_bands(r) for r in ledger.get_decisions(limit=1000)],
                      PROFILE)
    twin.countersign(signer.chain()[0], _opening(signer.witness_bundle(), 0))
    _decide(ledger, 1, {"x": 1, "y": 1}, "favourable")
    signer.commit(IDENTITY)
    with pytest.raises(WitnessRefusal, match=r"cannot be read from my replica's rows \(KeyError\)"):
        twin.countersign(signer.chain()[1], _opening(signer.witness_bundle(), 1))
    assert len(twin.chain()) == 1


def test_a_signer_whose_ledger_row_has_no_bands_refuses_to_commit_with_a_reason(ledger, tmp_path):  # noqa: F811  (the imported fixture)
    signer = _signer(ledger, tmp_path)
    signer.commit(IDENTITY, ROSTER)
    ledger.append_decision(_malformed_decision())
    with pytest.raises(ValueError, match=r"the bar cannot be read from the ledger's rows \(KeyError\)"):
        signer.commit(IDENTITY)


def _malformed_decision():
    from governance.ledger_postgres import GovernanceDecisionRecord
    return GovernanceDecisionRecord(
        action_type="governance_decision", node="mortgage", cassette_version="mortgage:t:1",
        input_data={"episode_id": "E9"}, policy_parameters={"governance_trigger": 1},
        reasoning="test", output={"approved": True, "live_lenses": {IDENTITY: {
            "outcome": "favourable", "binding": True, "status": "consistent"}}})
