"""Round 6, R6-1 and R6-2 (Step 47): the not-current flag reads the lens in force.

The flag is set on a decision when an approval under the lens in force,
recorded after the last commitment's last_row_id, is not in the bar that
commitment holds. An approval under another lens of the counterparty neither
sets it nor hides it.
"""
from Tests.test_bar_signer import IDENTITY, ROSTER, _decide, _signer, ledger  # noqa: F401  (fixture)
from Tests.test_floor_policy import marked_ledger  # noqa: F401  (fixture)

V2 = "binding_precedent:acme/precedent:2.0"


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
