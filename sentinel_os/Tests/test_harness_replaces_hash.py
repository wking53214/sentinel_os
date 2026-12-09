"""Step 80 (helper for step 81): GovernanceHarness.process seals a given
replaces_hash on the decision it writes, and the ledger names the newest
decision recorded for an episode id.

Run: pytest Tests/test_harness_replaces_hash.py -q
"""
import pytest

from sentinel_worker import _payload_to_episode
from Tests.test_binding_precedent_first_light import _chain, _decisions
from Tests.test_episode_conflict import _adapter, _cut


def test_a_replacement_is_sealed_and_becomes_the_newest(test_ledger):
    adapter = _adapter()
    harness = adapter.harness
    try:
        assert harness.ledger.latest_episode_decision_hash("R-1") is None
        first, count = _payload_to_episode(harness.cassette, _cut("R-1"))
        harness.process(first, count)
        [original] = _decisions(_chain())
        assert original["replaces_hash"] is None
        assert harness.ledger.latest_episode_decision_hash("R-1") == original["current_hash"]

        corrected, count = _payload_to_episode(harness.cassette, _cut("R-1", granted=200000.0))
        harness.process(corrected, count, replaces_hash=original["current_hash"])
        _, replacement = _decisions(_chain())
        assert replacement["replaces_hash"] == original["current_hash"]
        assert harness.ledger.latest_episode_decision_hash("R-1") == replacement["current_hash"]
        assert harness.ledger.verify_chain()["ok"] is True
    finally:
        adapter.shutdown()


def test_a_replacement_naming_no_decision_is_refused(test_ledger):
    adapter = _adapter()
    harness = adapter.harness
    try:
        episode, count = _payload_to_episode(harness.cassette, _cut("R-2"))
        with pytest.raises(Exception):
            harness.process(episode, count, replaces_hash="0" * 64)
        assert _decisions(_chain()) == []
    finally:
        adapter.shutdown()
