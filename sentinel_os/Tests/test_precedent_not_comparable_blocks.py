"""Step 78 (R2): a profile that blocks a break also blocks a decision it
cannot compare. With on_break "block", on_not_comparable defaults to
"block", and an explicit "flag" is refused, so leaving a factor out no
longer turns a blocked denial into a flagged one.

Run: pytest Tests/test_precedent_not_comparable_blocks.py -q
"""
import copy

from regulatory_cassette_interface import ACTION_BLOCK, ACTION_FLAG
from regulatory_cassettes import binding_precedent as bp
from Tests.test_binding_precedent import MIDDLE, PROFILE, STRONG, Book, roster  # noqa: F401


def test_a_blocking_profile_blocks_a_decision_with_a_factor_left_out(roster):  # noqa: F811
    profile, _ = roster
    blocking = dict(profile, on_break="block")
    assert bp.profile_violations(blocking) == []
    book = Book(blocking)
    book.decide(MIDDLE, "approve")
    [broken] = book.lens.review(book.material(STRONG, "deny"))
    assert broken.action == ACTION_BLOCK
    missing = {k: v for k, v in STRONG.items() if k != "dti"}
    [walked_around] = book.lens.review(book.material(missing, "deny"))
    assert walked_around.classification == "precedent_not_comparable"
    assert walked_around.action == ACTION_BLOCK


def test_a_blocking_profile_may_not_flag_what_it_cannot_compare(roster):  # noqa: F811
    profile, _ = roster
    found = bp.profile_violations(dict(profile, on_break="block", on_not_comparable="flag"))
    assert any("requires on_not_comparable 'block'" in v for v in found)
    assert bp.profile_violations(dict(profile, on_break="block",
                                      on_not_comparable="block")) == []


def test_a_flagging_profile_still_flags_by_default():
    book = Book(copy.deepcopy(PROFILE))
    [finding] = book.lens.review(book.material({"dti": 10}, "deny"))
    assert finding.action == ACTION_FLAG
