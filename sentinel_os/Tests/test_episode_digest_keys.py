"""Step 86: a mapping key JSON cannot write does not fail the decision's
write (retest 9, D4); keys that were text, and episodes that digested
before, digest as they did.

Run: pytest Tests/test_episode_digest_keys.py -q
"""
import pytest

from governance_harness import episode_digest
from Tests.test_episode_digest_sealed import _episode


@pytest.mark.parametrize("attributes", [{1: "a", "b": 2}, {("t",): 1}, {"n": {2: [{(1, 2): 3}]}}])
def test_a_non_text_key_digests(attributes):
    digest = episode_digest(_episode(attributes=attributes))
    assert len(digest) == 64 and digest == episode_digest(_episode(attributes=attributes))


def test_keys_json_could_already_write_digest_as_before():
    # an int key alone always worked: JSON wrote it as "1", and so does this
    assert episode_digest(_episode(attributes={1: "a"})) == episode_digest(
        _episode(attributes={"1": "a"}))
    assert episode_digest(_episode(attributes={True: "a"})) == episode_digest(
        _episode(attributes={"true": "a"}))


def test_step_95_int_keys_keep_the_digest_sealed_before_step_86():
    import hashlib
    import json
    from governance_harness import _digest_text
    episode = _episode(attributes={10: "a", 2: "b"})
    # the form the digest took before step 86: plain JSON, numbers sorted as numbers
    body = {"episode_id": episode.episode_id, "domain": episode.domain,
            "requested": episode.requested, "actual": episode.actual,
            "actor_report": episode.actor_report,
            "timeline": [__import__("dataclasses").asdict(e) for e in episode.timeline],
            "outcome_reasons": list(episode.outcome_reasons), "attributes": episode.attributes}
    before = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":"),
                                       ensure_ascii=False, default=_digest_text)
                            .encode("utf-8")).hexdigest()
    assert episode_digest(episode) == before
