"""Step 47: a factor may say which band a value exactly on a cut joins.

Run: pytest Tests/test_binding_precedent_on_cut.py -q
"""
import copy

import pytest

from regulatory_cassettes import binding_precedent as bp
from Tests.test_precedent_replay_attacks import PROFILE

MORTGAGE = dict(PROFILE, factors={
    "credit_score": {"direction": "higher", "bands": [620, 680, 740]},
    "dti_ratio": {"direction": "lower", "bands": [0.36, 0.43, 0.50], "on_cut": "lower"},
})


def _bands(**fields):
    bands, why = bp.bands_for(fields, MORTGAGE)
    assert why is None
    return bands


def test_a_value_on_a_cut_joins_the_band_above_by_default():
    assert _bands(credit_score=620, dti_ratio=0.40)["credit_score"] == 1
    assert _bands(credit_score=619, dti_ratio=0.40)["credit_score"] == 0


def test_on_cut_lower_puts_a_value_on_a_cut_in_the_band_below():
    assert _bands(credit_score=700, dti_ratio=0.43)["dti_ratio"] == 1      # up to 0.43
    assert _bands(credit_score=700, dti_ratio=0.4301)["dti_ratio"] == 2
    assert _bands(credit_score=700, dti_ratio=0.36)["dti_ratio"] == 0      # up to 0.36
    assert _bands(credit_score=700, dti_ratio=0.50)["dti_ratio"] == 2
    assert _bands(credit_score=700, dti_ratio=0.51)["dti_ratio"] == 3


def test_a_profile_without_the_key_bands_as_before():
    plain = copy.deepcopy(MORTGAGE)
    del plain["factors"]["dti_ratio"]["on_cut"]
    assert bp.bands_for({"credit_score": 700, "dti_ratio": 0.43}, plain)[0]["dti_ratio"] == 2
    assert bp.profile_violations(plain) == []


def test_an_on_cut_profile_is_valid():
    assert bp.profile_violations(MORTGAGE) == []


@pytest.mark.parametrize("value", ["below", "", None, 1, "Lower"])
def test_an_unknown_on_cut_is_refused(value):
    bad = copy.deepcopy(MORTGAGE)
    bad["factors"]["dti_ratio"]["on_cut"] = value
    assert any("on_cut must be" in v for v in bp.profile_violations(bad))
