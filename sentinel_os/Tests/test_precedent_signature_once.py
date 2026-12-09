"""Step 79 (R3): one reviewer signature acknowledges one decision. A
signature already recorded on an earlier entry is refused as
"signature_reused", live and on replay.

Run: pytest Tests/test_precedent_signature_once.py -q
"""
import copy

from regulatory_cassettes import binding_precedent as bp
from Tests.test_binding_precedent import MIDDLE, STRONG, Book, _signed, roster  # noqa: F401


def test_a_signature_that_cleared_one_decision_clears_no_other(roster):  # noqa: F811
    profile, private = roster
    book = Book(profile)
    book.decide(MIDDLE, "approve")
    review = _signed(book, private)
    first = book.decide(STRONG, "deny", review)
    assert first["status"] == bp.STATUS_BREAK_ACKNOWLEDGED
    again = book.decide(STRONG, "deny", copy.deepcopy(review))
    assert again["status"] == bp.STATUS_BREAK_UNEXPLAINED
    assert again["review_refused"] == bp.REJECTED_REUSED
    assert "review_signature" not in again
    assert bp.recheck_rows(book.rows, book.lens.identity, profile)["ok"] is True


def test_replay_refuses_a_reused_signature_written_onto_a_row(roster):  # noqa: F811
    profile, private = roster
    book = Book(profile)
    book.decide(MIDDLE, "approve")
    review = _signed(book, private)
    first = book.decide(STRONG, "deny", review)
    book.decide(STRONG, "deny")
    forged = copy.deepcopy(book.rows)
    entry = forged[2]["output"][bp.OUTPUT_KEY][book.lens.identity]
    # the honest third entry, rewritten to claim the second one's sign-off
    entry.update({key: first[key] for key in
                  ("status", "reason", "reviewer", "subject", "review_signature")})
    result = bp.recheck_rows(forged, book.lens.identity, profile)
    assert result["ok"] is False
    [mismatch] = result["mismatches"]
    assert mismatch["hash"] == "h2" and "status" in mismatch["fields"]
    assert mismatch["recomputed"]["status"] == bp.STATUS_BREAK_UNEXPLAINED
