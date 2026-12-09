"""Step 90 (retest 10, defects 1 and 4): a correction is judged against the
decision it replaces, so it cannot reuse that decision's reviewer signature,
and turning a binding approval into a denial on the same facts is a break
that needs a sign-off, not a quiet way to remove a precedent.

Run: pytest Tests/test_precedent_correction_judged.py -q
"""
import copy

from regulatory_cassette_interface import ACTION_BLOCK
from regulatory_cassettes import binding_precedent as bp
from Tests.test_binding_precedent import MIDDLE, STRONG, Book, _signed, roster  # noqa: F401


class CaseBook(Book):
    """Book whose rows name their case, as ledger rows do (input_data)."""

    def decide(self, fields, decision, review=None, subject="app"):
        entry = self.lens.annotate(self.material(fields, decision, review, subject=subject))
        self.rows.append({"current_hash": f"h{len(self.rows)}",
                          "input_data": {"episode_id": subject},
                          "output": {"approved": True,
                                     bp.OUTPUT_KEY: {self.lens.identity: entry}}})
        return entry


def test_a_correction_cannot_reuse_the_signature_of_the_decision_it_replaces(roster):  # noqa: F811
    profile, private = roster
    book = CaseBook(profile)
    book.decide(MIDDLE, "approve", subject="other")
    review = _signed(book, private)
    first = book.decide(STRONG, "deny", review)
    assert first["status"] == bp.STATUS_BREAK_ACKNOWLEDGED
    corrected = book.decide(STRONG, "deny", copy.deepcopy(review))     # same case, same sign-off
    assert corrected["status"] == bp.STATUS_BREAK_UNEXPLAINED
    assert corrected["review_refused"] == bp.REJECTED_REUSED
    assert bp.recheck_rows(book.rows, book.lens.identity, profile)["ok"] is True


def test_correcting_a_binding_approval_away_is_itself_a_blocked_break(roster):  # noqa: F811
    profile, _ = roster
    book = CaseBook(dict(profile, on_break="block"))
    book.decide(MIDDLE, "approve", subject="middle")
    [finding] = book.lens.review(book.material(MIDDLE, "deny", subject="middle"))
    assert finding.classification == "precedent_break_unexplained"
    assert finding.action == ACTION_BLOCK
    [later] = book.lens.review(book.material(STRONG, "deny", subject="strong"))
    assert later.action == ACTION_BLOCK                                 # still held to it


def test_after_the_correction_only_the_newest_decision_binds(roster):  # noqa: F811
    profile, _ = roster
    book = CaseBook(profile)
    book.decide(MIDDLE, "approve", subject="middle")
    correction = book.decide(MIDDLE, "deny", subject="middle")
    assert correction["against"] == ["h0"] and correction["pool_size"] == 1
    later = book.decide(STRONG, "deny", subject="strong")
    assert "h0" not in later["against"] and later["pool_size"] == 1
    assert bp.recheck_rows(book.rows, book.lens.identity, profile)["ok"] is True
    assert [p["hash"] for p in bp.precedents_from_rows(book.rows, book.lens.identity)] == [
        "h1", "h2"]


def test_step_91_without_a_correction_nothing_is_rescanned(monkeypatch):
    """Retest 10, defect 3: every row rescanned the pool, so a cold rebuild
    of the live index took quadratic time. Only a correction pays now."""
    calls = []
    real = bp._without_episode
    monkeypatch.setattr(bp, "_without_episode", lambda pool, ep: calls.append(ep) or real(pool, ep))
    book = CaseBook()
    for i, fields in enumerate([MIDDLE, STRONG, MIDDLE, STRONG]):
        book.decide(fields, "approve", subject=f"case-{i}")
    bp.precedents_from_rows(book.rows, book.lens.identity)
    index = bp.PrecedentIndex(book.lens.identity, book.lens._profile)
    index.refresh(lambda limit: book.rows[-limit:])
    assert calls == []
    book.decide(MIDDLE, "deny", subject="case-0")
    bp.precedents_from_rows(book.rows, book.lens.identity)
    assert calls == ["case-0"]


def test_step_98_a_correction_the_lens_cannot_compare_leaves_the_precedent_standing(roster):  # noqa: F811
    profile, _ = roster
    book = CaseBook(profile)
    book.decide(MIDDLE, "approve", subject="middle")
    partial = {name: value for name, value in MIDDLE.items() if name != "dti"}
    corrected = book.decide(partial, "deny", subject="middle")
    assert corrected["status"] == bp.STATUS_NOT_COMPARABLE
    # the approval still binds: a stronger applicant denied later breaks with it
    later = book.decide(STRONG, "deny", subject="strong")
    assert later["status"] == bp.STATUS_BREAK_UNEXPLAINED and later["against"] == ["h0"]
    assert [p["hash"] for p in bp.precedents_from_rows(book.rows, book.lens.identity)] == [
        "h0", "h2"]
    assert bp.recheck_rows(book.rows, book.lens.identity, profile)["ok"] is True
