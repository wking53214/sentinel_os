"""The rule-based why-explainer: a reason built only from computed values."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from governance.drift_core_v1 import DriftSignal
from governance.self_heal_v1 import HealBand
from governance.why_explainer import Explanation, RuleBasedExplainer, WhyExplainer


def _signal(current=50.0):
    return DriftSignal(node="auth", baseline_value=20.0, current_value=current,
                       rel_change=(current - 20.0) / 20.0, breached=True,
                       n_current=40, reason="p90_rel_change")


def _explain(current, band=HealBand(4.0, 120.0), previous=20.0):
    applied, clamped = band.clamp(current)
    return RuleBasedExplainer().explain(
        signal=_signal(current), band=band, kind="expected_wait",
        previous=previous, proposed=current, applied=applied, clamped=clamped)


def test_unclamped_reason_names_the_drift_and_nothing_more():
    e = _explain(50.0)
    assert e.source == "rule"
    assert "auth" in e.narrative and "20.0s -> 50.0s" in e.narrative
    assert "breached the drift threshold" in e.narrative
    assert "clamped" not in e.narrative
    assert len(e.factors) == 1
    assert "+150% change" in e.factors[0] and "40 samples" in e.factors[0]
    assert "p90_rel_change" in e.factors[0]


def test_clamped_reason_says_so_and_names_the_band():
    e = _explain(500.0)
    assert "clamped to the healing band" in e.narrative
    assert "20.0s -> 120.0s" in e.narrative
    assert len(e.factors) == 2
    assert "[4.0s, 120.0s]" in e.factors[1] and "clamped to 120.0s" in e.factors[1]
    assert e.evidence["clamped"] is True


def test_evidence_is_exactly_the_computed_values():
    e = _explain(50.0)
    assert e.evidence == {
        "node": "auth", "baseline_value": 20.0, "current_value": 50.0,
        "rel_change": 1.5, "sample_size": 40, "drift_reason_code": "p90_rel_change",
        "band_lo": 4.0, "band_hi": 120.0, "clamped": False,
    }
    assert e.policy_or_threshold == "healing band [4.0, 120.0] for kind=expected_wait"


def test_same_inputs_give_the_same_explanation():
    assert _explain(77.0) == _explain(77.0)
    assert _explain(77.0).to_dict() == _explain(77.0).to_dict()


def test_to_dict_is_plain_json_data_and_a_copy():
    import json
    e = _explain(500.0)
    d = e.to_dict()
    assert set(d) == {"narrative", "factors", "evidence", "policy_or_threshold", "source"}
    json.dumps(d)
    d["factors"].append("tampered")
    d["evidence"]["node"] = "tampered"
    assert len(e.factors) == 2 and e.evidence["node"] == "auth"


def test_rule_explainer_is_a_why_explainer_and_no_model_explainer_is_offered():
    import governance.why_explainer as mod
    assert isinstance(RuleBasedExplainer(), WhyExplainer)
    assert isinstance(_explain(50.0), Explanation)
    assert not hasattr(mod, "ClaudeReasoningExplainer")
