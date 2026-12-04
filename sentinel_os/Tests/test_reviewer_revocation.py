"""
Reviewer revocation: a named, recorded act from which one reviewer's key
stops counting for one Binding Precedent lens identity.

The sealed roster is not edited (that would be another lens). What the
reviewer signed before the revocation row still replays; what they sign
after it acknowledges nothing, on the live path and in the replay alike.

Run: pytest Tests/test_reviewer_revocation.py -q
"""
import copy

import pytest

import twin_custody as tc
from canonical_fields import CONTRACT_CANONICAL_FIELDS, REVIEWER_REVOCATION_RECORD_KIND
from regulatory_cassettes import binding_precedent as bp
from Tests.test_floor_policy import OFFICER, _chain, marked_ledger  # noqa: F401  (marked_ledger: fixture)
from Tests.test_precedent_replay_attacks import (MIDDLE, PROFILE, REVIEWER, STRONG, Record,
                                                 _seal, vp)

SECOND = "j.okafor"


def _signed(record, private, subject, reviewer=REVIEWER, fields=STRONG):
    bands, _ = bp.bands_for(fields, record.profile)
    return {"reason": "fraud_indicator", "reviewer": reviewer,
            "signature": bp.sign_review(record.identity, subject, bands, bp.OUTCOME_ADVERSE,
                                        "fraud_indicator", reviewer, private)}


def _revocation(record, reviewer=REVIEWER, who=OFFICER, identity=None):
    return {"id": len(record.rows) + 1, "record_kind": REVIEWER_REVOCATION_RECORD_KIND,
            "cassette_version": identity or record.identity, "authorized_by": who,
            "data": {"lens_identity": identity or record.identity, "reviewer": reviewer,
                     "revoked_at": "2026-12-04T00:00:00+00:00"}}


@pytest.fixture
def desk():
    """Two declared reviewers; the lens learns who is revoked from the rows."""
    keys = {name: tc.generate_signing_keypair() for name in (REVIEWER, SECOND)}
    record = Record(dict(PROFILE, on_break="block",
                         reviewers={name: public for name, (_, public) in keys.items()}))
    record.lens._revocations = lambda: [
        gone for gone in (bp.revocation_of_row(row, record.identity) for row in record.rows)
        if gone is not None]
    record.decide(MIDDLE, "approve")
    return record, {name: private for name, (private, _) in keys.items()}


def test_the_record_kind_is_hashed_through_the_one_shared_list():
    assert CONTRACT_CANONICAL_FIELDS[REVIEWER_REVOCATION_RECORD_KIND] == (
        "lens_identity", "reviewer", "revoked_at")
    assert bp.REVOCATION_KIND == REVIEWER_REVOCATION_RECORD_KIND


def test_a_revoked_reviewers_later_sign_off_acknowledges_nothing(desk):
    record, private = desk
    before = record.decide(STRONG, "deny", subject="one",
                           review=_signed(record, private[REVIEWER], "one"))
    assert before["status"] == bp.STATUS_BREAK_ACKNOWLEDGED

    record.rows = _seal(record.rows + [_revocation(record)])
    after = record.decide(STRONG, "deny", subject="two",
                          review=_signed(record, private[REVIEWER], "two"))
    assert after["status"] == bp.STATUS_BREAK_UNEXPLAINED
    assert after["review_refused"] == bp.REJECTED_REVOKED
    other = record.decide(STRONG, "deny", subject="three",
                          review=_signed(record, private[SECOND], "three", SECOND))
    assert other["status"] == bp.STATUS_BREAK_ACKNOWLEDGED       # only the one named is revoked

    # the replay agrees with all of it, and the earlier sign-off still stands
    assert bp.recheck_rows(record.rows, record.identity, record.profile) == {
        "ok": True, "checked": 4, "mismatches": []}
    assert record.verdict()["verdict"] == vp.CONSISTENT


def test_a_sign_off_backdated_past_the_revocation_is_caught(desk):
    """After the revocation the operator seals a new acknowledgment with the
    revoked reviewer's (compromised) key. The replay refuses it."""
    record, private = desk
    record.rows = _seal(record.rows + [_revocation(record)])
    honest = record.decide(STRONG, "deny", subject="two")
    assert honest["status"] == bp.STATUS_BREAK_UNEXPLAINED
    forged = copy.deepcopy(record.rows)
    review = _signed(record, private[REVIEWER], "two")
    record.entry(forged, -1).update(status=bp.STATUS_BREAK_ACKNOWLEDGED, reason=review["reason"],
                                    reviewer=REVIEWER, subject="two",
                                    review_signature=review["signature"])
    replay = bp.recheck_rows(_seal(forged), record.identity, record.profile)
    assert replay["ok"] is False
    assert replay["mismatches"][0]["recomputed"]["status"] == bp.STATUS_BREAK_UNEXPLAINED


def test_removing_the_revocation_row_breaks_the_chain(desk):
    """What stops a revocation being quietly dropped is the chain, not the
    replay: the row is hashed and linked like any other, so taking it out
    breaks the link of the row after it. (Dropping it and re-sealing every
    later row is the head anchor's and the customer witness's to catch, as
    for any other row.)"""
    record, private = desk
    record.rows = _seal(record.rows + [_revocation(record)])
    record.decide(STRONG, "deny", subject="two", review=_signed(record, private[REVIEWER], "two"))
    assert tc.verify_rows(record.rows) is None
    without = [row for row in record.rows
               if row["record_kind"] != REVIEWER_REVOCATION_RECORD_KIND]
    failing = tc.verify_rows(without)
    assert failing is not None and failing[0] == without[-1]["id"]
    assert record.verdict(without)["verdict"] == vp.INCONSISTENT


@pytest.mark.parametrize("change", [
    lambda row: row.update(authorized_by=None),
    lambda row: row.update(authorized_by="  "),
    lambda row: row["data"].update(lens_identity="regulatory:another_lens:1.0"),
    lambda row: row["data"].update(reviewer=""),
    lambda row: row.update(data=None),
    lambda row: row.update(record_kind="floor_policy"),
])
def test_only_a_named_revocation_for_this_lens_revokes(desk, change):
    record, _ = desk
    row = _revocation(record)
    assert bp.revocation_of_row(row, record.identity) == REVIEWER
    change(row)
    assert bp.revocation_of_row(row, record.identity) is None


def test_revoking_everyone_does_not_fall_back_to_names_alone(desk):
    record, private = desk
    record.rows = _seal(record.rows + [_revocation(record), _revocation(record, SECOND)])
    for review in ({"reason": "fraud_indicator", "reviewer": REVIEWER},
                   _signed(record, private[SECOND], "x", SECOND)):
        entry = record.decide(STRONG, "deny", subject="x", review=review)
        assert entry["status"] == bp.STATUS_BREAK_UNEXPLAINED


# --- on the real ledger ------------------------------------------------------

LENS = "regulatory:mortgage_precedent:1.0"


def test_the_ledger_records_a_revocation_once_and_the_witness_recomputes_it(marked_ledger):  # noqa: F811
    ledger = marked_ledger
    assert ledger.revoked_reviewers(LENS) == []
    made = ledger.record_reviewer_revocation(LENS, REVIEWER, OFFICER)
    assert made["status"] == "created"
    assert ledger.record_reviewer_revocation(LENS, REVIEWER, OFFICER)["status"] == "unchanged"
    ledger.record_reviewer_revocation(LENS, SECOND, OFFICER)
    ledger.record_reviewer_revocation("regulatory:another_lens:1.0", "someone", OFFICER)
    assert ledger.revoked_reviewers(LENS) == [REVIEWER, SECOND]
    assert bp.ledger_revocations_source(ledger, LENS)() == [REVIEWER, SECOND]

    rows = _chain()
    written = [row for row in rows if row["record_kind"] == REVIEWER_REVOCATION_RECORD_KIND]
    assert len(written) == 3 and all(row["authorized_by"] == OFFICER for row in written)
    assert bp.revocation_of_row(written[0], LENS) == REVIEWER
    assert ledger.verify_chain(mode="audit")["ok"] is True
    assert tc.verify_rows(rows) is None

    for change in (lambda row: row["data"].update(reviewer=SECOND),
                   lambda row: row["data"].update(lens_identity="regulatory:another_lens:1.0"),
                   lambda row: row.update(authorized_by="someone else")):
        edited = copy.deepcopy(rows)
        target = next(row for row in edited
                      if row["record_kind"] == REVIEWER_REVOCATION_RECORD_KIND)
        change(target)
        failing = tc.verify_rows(edited)
        assert failing is not None and failing[0] == target["id"]


@pytest.mark.parametrize("lens, reviewer, who", [
    ("", REVIEWER, OFFICER), (LENS, " ", OFFICER), (LENS, REVIEWER, None), (LENS, REVIEWER, "")])
def test_a_revocation_needs_a_lens_a_reviewer_and_a_name(marked_ledger, lens, reviewer, who):  # noqa: F811
    with pytest.raises(ValueError):
        marked_ledger.record_reviewer_revocation(lens, reviewer, who)
    assert marked_ledger.revoked_reviewers(LENS) == []
