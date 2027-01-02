"""A label that is not text, and a correction that does not say one thing.

jsonb hands every object key back as text. Number labels sort differently as
numbers ({2, 10}) than as text ({"10", "2"}), so the content hash the writer
took was not the one either verifier recomputed, and an honest row read as
tampered for good.
Delivery record: docs/delivery-records/APPLY_text_labels_and_corrections.md.
"""
import os
import sys
import uuid

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_cns_decision_hardening import FIELDS, _count, _with  # noqa: E402
from test_governance_harness_stress import PG_CONFIG, requires_pg  # noqa: E402

NUMBERED = {2: "low", 10: "high"}


# ---------------------------------------------------------------------------
# Step 1: a label that is not text is refused in decision data
# ---------------------------------------------------------------------------

@requires_pg
@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("value", [NUMBERED, {"rows": [{"bands": NUMBERED}]}, {True: "x"}])
def test_a_label_that_is_not_text_is_refused_in_every_hashed_field(test_ledger, field, value):
    from test_verdict_receipts import _params
    before = _count()
    with pytest.raises(ValueError, match=rf"{field}\['probe'\].* would not be stored as given"):
        test_ledger.append_decision(_with(field, "probe", value), governance_params=_params())
    assert _count() == before


@requires_pg
@pytest.mark.parametrize("where", ["fields", "detail"])
def test_a_label_that_is_not_text_is_refused_inside_an_observed_event(test_ledger, where):
    from event_v1 import make_event
    from test_observed_event_layer import _events, _params, _record
    events = _events("EPLABEL")
    first = events[0]
    nested = {"probe": [NUMBERED]}
    events[0] = make_event(
        event_id=first.event_id, episode_id=first.episode_id, domain=first.domain,
        kind=first.kind, occurred_at=first.occurred_at, observed_at=first.observed_at,
        source=first.source, provenance=first.provenance, method=first.method,
        fields=dict(first.fields, **(nested if where == "fields" else {})),
        detail=nested if where == "detail" else {})
    before = _count()
    with pytest.raises(ValueError, match="observed event .* would not be stored"):
        test_ledger.append_decision(_record("EPLABEL", events), governance_params=_params(),
                                    observed_events=events)
    assert _count() == before


@requires_pg
def test_labels_that_only_look_like_numbers_are_written_and_verified_by_both(test_ledger):
    import twin_custody as tc
    from test_verdict_receipts import _params, _rows
    looks = {"620": "fair", "1000": "ceiling"}
    for field in FIELDS:
        assert test_ledger.append_decision(_with(field, "probe", looks), governance_params=_params())
    assert test_ledger.verify_chain()["ok"]
    assert tc.verify_rows(_rows()) is None


# ---------------------------------------------------------------------------
# Step 2: a rule set with such a label is refused before it governs
# ---------------------------------------------------------------------------

def _cassette(bands):
    from cassette_interface import CassetteConfig
    from cassettes.mortgage_cassette import MortgageCassette
    tag = uuid.uuid4().hex[:8]

    class _Cassette(MortgageCassette):
        def get_config(self):
            return CassetteConfig(name=f"labels-{tag}", version="1.0.0",
                                  description="d", domain="mortgage")

        def get_governance_parameters(self):
            declared = super().get_governance_parameters()
            if bands is not None:
                declared["governance_trigger"]["metadata"]["score_bands"] = bands
            return declared

    return _Cassette()


@requires_pg
@pytest.mark.parametrize("bands", [{620: "fair", 1000: "ceiling"}, {620: "fair", "note": "x"}])
def test_a_rule_set_with_a_label_that_is_not_text_does_not_start(bands):
    from governance_harness import GovernanceHarness
    with pytest.raises(ValueError, match=r"score_bands.* would not be stored as given"):
        GovernanceHarness(PG_CONFIG, _cassette(bands))


@requires_pg
def test_a_refused_rule_set_leaves_the_current_one_governing():
    from governance_harness import GovernanceHarness
    current = _cassette(None)
    harness = GovernanceHarness(PG_CONFIG, current)
    try:
        before = _count()
        with pytest.raises(ValueError, match="would not be stored as given"):
            harness.swap_cassette(_cassette({620: "fair", 1000: "ceiling"}))
        assert harness.cassette is current
        assert _count() == before
    finally:
        harness.shutdown()


# ---------------------------------------------------------------------------
# Step 3: a correction says one thing, as a decision must
# ---------------------------------------------------------------------------

@pytest.fixture
def decided_id(test_ledger):
    from test_verdict_receipts import _params, _record, _rows
    assert test_ledger.append_decision(_record(), governance_params=_params())
    return _rows("record_kind = 'governance_decision'")[-1]["id"]


@requires_pg
@pytest.mark.parametrize("corrected", [
    {"approved": "false"}, {"approved": 1}, {"safe": None},
    {"approved": True, "safe": False}, {"approved": False, "safe": True},
])
def test_a_correction_that_does_not_say_one_thing_is_refused(test_ledger, decided_id, corrected):
    before = _count()
    with pytest.raises(ValueError, match="Supersession rejected: output"):
        test_ledger.supersede_decision(decided_id, "ann", "appeal", corrected)
    assert _count() == before


@requires_pg
@pytest.mark.parametrize("corrected", [
    {"approved": False}, {"safe": True}, {"approved": True, "safe": True}, {"outcome": "approved"},
])
def test_a_clear_correction_is_written_and_verified_by_both(test_ledger, decided_id, corrected):
    import twin_custody as tc
    from test_verdict_receipts import _rows
    assert test_ledger.supersede_decision(decided_id, "ann", "appeal", corrected)
    assert test_ledger.verify_chain()["ok"]
    assert tc.verify_rows(_rows()) is None
