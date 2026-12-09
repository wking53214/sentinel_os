"""Step 68: each recorded governance decision seals a digest of the episode it
judged, so a changed resubmission under the same id can be told from a
redelivery.

Run: pytest Tests/test_episode_digest_sealed.py -q
"""
import pytest

from episode import make_episode
from governance_harness import EPISODE_DIGEST_KEY, episode_digest


def _episode(**change):
    fields = dict(requested={"outcome": "approved", "amount": 300000.0},
                  actual={"outcome": "approved", "amount": 300000.0},
                  outcome_reasons=(), attributes={"credit_score": 700, "dti_ratio": 0.4})
    fields.update(change)
    return make_episode("D-1", "mortgage", **fields)


def test_the_same_episode_gives_the_same_full_length_digest():
    first, again = episode_digest(_episode()), episode_digest(_episode())
    assert first == again and len(first) == 64
    reordered = _episode(attributes={"dti_ratio": 0.4, "credit_score": 700})
    assert episode_digest(reordered) == first


@pytest.mark.parametrize("change", [
    {"actual": {"outcome": "approved", "amount": 250000.0},
     "outcome_reasons": ("appraised value came in below contract price",)},
    {"actual": {"outcome": "denied", "amount": 0.0}, "outcome_reasons": ("high DTI",)},
    {"attributes": {"credit_score": 701, "dti_ratio": 0.4}},
    {"requested": {"outcome": "approved", "amount": 310000.0},
     "actual": {"outcome": "approved", "amount": 310000.0}},
])
def test_any_changed_content_changes_the_digest(change):
    assert episode_digest(_episode(**change)) != episode_digest(_episode())


def test_a_recorded_decision_seals_the_digest_in_its_hashed_output(test_ledger):
    from Tests.test_precedent_records_every_decision import ModedDecider
    from Tests.test_worker_precedent_watch_only import PG_CONFIG
    from cassettes.mortgage_cassette import MortgageCassette
    from governance_harness import GovernanceHarness
    harness = GovernanceHarness(PG_CONFIG, MortgageCassette())
    harness.decider = ModedDecider()
    try:
        episode = _episode(actual={"outcome": "denied", "amount": 0.0}, outcome_reasons=("high DTI",))
        harness.process(episode, 2)
        [row] = harness.ledger.get_decisions(limit=10)
        assert row["output"][EPISODE_DIGEST_KEY] == episode_digest(episode)
        assert harness.ledger.verify_chain()["ok"]
    finally:
        harness.shutdown()


@pytest.mark.parametrize("value", [__import__("decimal").Decimal("0.43"),
                                   __import__("datetime").date(2026, 12, 5),
                                   {"b", "a"}])
def test_step_72_a_value_json_has_no_form_for_still_gets_a_digest(value):
    """Retest 8, D4: a library caller's Decimal, date or set raised out of the write."""
    first = episode_digest(_episode(attributes={"credit_score": 700, "extra": value}))
    assert first == episode_digest(_episode(attributes={"credit_score": 700, "extra": value}))
    assert len(first) == 64
