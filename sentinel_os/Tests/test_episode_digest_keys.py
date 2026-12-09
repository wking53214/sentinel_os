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
