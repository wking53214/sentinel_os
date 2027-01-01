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


def test_a_statement_cannot_hide_a_revocation_by_leaving_its_row_out(desk, monkeypatch):
    """The writer seals an acknowledgment made with a revoked reviewer's key
    after the revocation, re-seals the chain, and signs a statement made over
    the decision rows alone (where the revocation row is not). The customer
    checks it. Over the decision rows alone, or over the chain with its first
    rows cut off, it is refused: a selection of the chain cannot show what it
    leaves out. Over the whole chain it fails on the replay."""
    import equal_footing as ef
    record, private = desk
    record.rows = _seal(record.rows + [_revocation(record)])
    record.decide(STRONG, "deny", subject="two")
    forged = copy.deepcopy(record.rows)
    review = _signed(record, private[REVIEWER], "two")
    record.entry(forged, -1).update(status=bp.STATUS_BREAK_ACKNOWLEDGED, reason=review["reason"],
                                    reviewer=REVIEWER, subject="two",
                                    review_signature=review["signature"])
    forged = _seal(forged)
    decision = forged[-1]["current_hash"]
    decisions = [row for row in forged if row["record_kind"] == bp.DECISION_KIND]
    signer, public = tc.generate_signing_keypair()

    with monkeypatch.context() as m:                # the writer's own tooling skips the link check
        m.setattr(ef, "_first_gap", lambda rows: None, raising=False)
        statement = ef.build_statement(decisions, decision, record.identity, record.profile,
                                       record.content_hash, signer, public)

    def check(rows):
        return ef.verify_statement(statement, rows, record.profile, record.content_hash,
                                   public, lens_identity=record.identity)

    for selection in (decisions, forged[1:]):
        result = check(selection)
        assert result["ok"] is False
        assert any("not the unbroken chain" in p for p in result["problems"])
    whole = check(forged)
    assert whole["ok"] is False
    assert any("does not recheck" in p for p in whole["problems"])


def test_a_revocation_reaches_only_the_counterparty_whose_lens_it_names(desk):
    """Two counterparties share a ledger under the same lens name and
    version, and the same reviewer is on both rosters. Revoking the reviewer
    under one counterparty's lens does not revoke them under the other's:
    the revocation names a lens identity, and the counterparty is part of
    it. Each counterparty's lens needs its own revocation row."""
    record, private = desk
    elsewhere = bp.BindingPrecedentLens(
        name="mortgage_precedent", version="1.0",
        profile=dict(record.profile, counterparty_id="borealis_bank"),
        precedent_source=lambda limit: [], regulation="reg", authority="test").identity
    assert elsewhere != record.identity
    assert bp.counterparty_of(elsewhere) == "borealis_bank"

    record.rows = _seal(record.rows + [_revocation(record, identity=elsewhere)])
    assert bp.revocation_of_row(record.rows[-1], record.identity) is None
    here = record.decide(STRONG, "deny", subject="two",
                         review=_signed(record, private[REVIEWER], "two"))
    assert here["status"] == bp.STATUS_BREAK_ACKNOWLEDGED
    assert bp.recheck_rows(record.rows, record.identity, record.profile)["ok"] is True

    record.rows = _seal(record.rows + [_revocation(record)])
    after = record.decide(STRONG, "deny", subject="three",
                          review=_signed(record, private[REVIEWER], "three"))
    assert after["review_refused"] == bp.REJECTED_REVOKED
    assert bp.recheck_rows(record.rows, record.identity, record.profile)["ok"] is True


def test_a_revocation_counts_on_a_lens_that_declares_no_roster():
    """With no roster a listed reason and a name are all a sign-off has, and
    the command says a revocation stops the name counting. It does, live and
    in the replay; a sign-off before the revocation row stands."""
    record = Record()                   # PROFILE declares no roster, and flags breaks
    assert not record.profile.get(bp.REVIEWERS_KEY)
    record.lens._revocations = lambda: [
        gone for gone in (bp.revocation_of_row(row, record.identity) for row in record.rows)
        if gone is not None]
    record.decide(MIDDLE, "approve")
    named = {"reason": "fraud_indicator", "reviewer": REVIEWER}
    before = record.decide(STRONG, "deny", subject="one", review=dict(named))
    assert before["status"] == bp.STATUS_BREAK_ACKNOWLEDGED
    record.rows = _seal(record.rows + [_revocation(record)])
    after = record.decide(STRONG, "deny", subject="two", review=dict(named))
    assert after["status"] == bp.STATUS_BREAK_UNEXPLAINED
    assert after["review_refused"] == bp.REJECTED_REVOKED
    assert bp.recheck_rows(record.rows, record.identity, record.profile)["ok"] is True

    forged = copy.deepcopy(record.rows)
    record.entry(forged, -1).update(status=bp.STATUS_BREAK_ACKNOWLEDGED, reason="fraud_indicator",
                                    reviewer=REVIEWER)
    record.entry(forged, -1).pop("review_refused", None)
    replay = bp.recheck_rows(_seal(forged), record.identity, record.profile)
    assert replay["ok"] is False
    assert replay["mismatches"][0]["recomputed"]["status"] == bp.STATUS_BREAK_UNEXPLAINED


def test_revoking_everyone_does_not_fall_back_to_names_alone(desk):
    record, private = desk
    record.rows = _seal(record.rows + [_revocation(record), _revocation(record, SECOND)])
    for review in ({"reason": "fraud_indicator", "reviewer": REVIEWER},
                   _signed(record, private[SECOND], "x", SECOND)):
        entry = record.decide(STRONG, "deny", subject="x", review=review)
        assert entry["status"] == bp.STATUS_BREAK_UNEXPLAINED


# --- on the real ledger ------------------------------------------------------

LENS = "regulatory:acme_lending/mortgage_precedent:1.0"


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


# --- the command a person runs -------------------------------------------------

def _command():
    import importlib.util
    import os
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "scripts", "record_reviewer_revocation.py")
    spec = importlib.util.spec_from_file_location("record_reviewer_revocation", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_command_revokes_once_shows_and_writes_nothing_on_show(marked_ledger, monkeypatch, capsys):  # noqa: F811
    from Tests.conftest import PG_CONFIG as RAW
    monkeypatch.setenv("POSTGRES_PASSWORD", RAW["password"])
    command = _command()
    assert command.main(["--lens", LENS, "--show"]) == 0
    assert "no reviewer is revoked" in capsys.readouterr().out
    before = len(_chain())

    assert command.main(["--lens", LENS, "--reviewer", REVIEWER, "--by", OFFICER]) == 0
    said = capsys.readouterr().out
    assert f"{REVIEWER} is revoked from this row, recorded by {OFFICER}" in said
    row_hash = [row for row in _chain()
                if row["record_kind"] == REVIEWER_REVOCATION_RECORD_KIND][0]["current_hash"]
    assert f"(row hash {row_hash})" in said
    assert command.main(["--lens", LENS, "--reviewer", REVIEWER, "--by", OFFICER]) == 0
    assert "already revoked; nothing written" in capsys.readouterr().out
    written = [row for row in _chain() if row["record_kind"] == REVIEWER_REVOCATION_RECORD_KIND]
    assert [(row["data"]["reviewer"], row["authorized_by"]) for row in written] == [
        (REVIEWER, OFFICER)]

    count = len(_chain())
    assert count > before
    assert command.main(["--lens", LENS, "--show"]) == 0
    assert capsys.readouterr().out.strip() == f"{LENS}: {REVIEWER}"
    assert len(_chain()) == count


@pytest.mark.parametrize("argv", [
    ["--lens", LENS],
    ["--lens", LENS, "--reviewer", REVIEWER],
    ["--lens", LENS, "--reviewer", REVIEWER, "--by", "  "],
    ["--lens", LENS, "--reviewer", REVIEWER, "--by", OFFICER, "--show"],
    ["--lens", " ", "--show"],
    ["--reviewer", REVIEWER, "--by", OFFICER],
])
def test_the_command_refuses_before_it_touches_the_ledger(marked_ledger, monkeypatch, argv):  # noqa: F811
    from Tests.conftest import PG_CONFIG as RAW
    monkeypatch.setenv("POSTGRES_PASSWORD", RAW["password"])
    before = len(_chain())
    with pytest.raises(SystemExit) as stop:
        _command().main(argv)
    assert stop.value.code == 2
    assert len(_chain()) == before


@pytest.mark.parametrize("argv", [
    ["--lens", "regulatory:mortgage_precedent:1.0", "--reviewer", REVIEWER, "--by", OFFICER],
    ["--lens", "regulatory:mortgage_precedent:1.0", "--show"],
    ["--lens", LENS, "--reviewer", REVIEWER + " ", "--by", OFFICER],
    ["--lens", LENS, "--reviewer", " " + REVIEWER, "--by", OFFICER],
])
def test_the_command_refuses_an_identity_or_name_that_would_revoke_no_one(  # noqa: F811
        marked_ledger, monkeypatch, capsys, argv):  # noqa: F811
    """An identity naming no counterparty (the form before counterparty
    scoping) is no Binding Precedent lens's, and a name with a stray space
    is no roster's: either would be recorded and revoke no one."""
    from Tests.conftest import PG_CONFIG as RAW
    monkeypatch.setenv("POSTGRES_PASSWORD", RAW["password"])
    before = len(_chain())
    with pytest.raises(SystemExit) as stop:
        _command().main(argv)
    assert stop.value.code == 2
    assert len(_chain()) == before
    said = capsys.readouterr().err
    assert "names no counterparty" in said or "leading or trailing spaces" in said


@pytest.mark.parametrize("lens, reviewer", [
    (LENS, REVIEWER + " "), (LENS, " " + REVIEWER), (LENS + " ", REVIEWER)])
def test_the_ledger_refuses_a_name_or_identity_with_stray_spaces(marked_ledger, lens, reviewer):  # noqa: F811
    with pytest.raises(ValueError, match="leading or trailing spaces"):
        marked_ledger.record_reviewer_revocation(lens, reviewer, OFFICER)
    assert [row for row in _chain()
            if row["record_kind"] == REVIEWER_REVOCATION_RECORD_KIND] == []


def test_the_command_has_no_default_credentials(marked_ledger, monkeypatch):  # noqa: F811
    monkeypatch.delenv("ICEBERG_LEDGER_RUNTIME_PASSWORD", raising=False)
    with pytest.raises(SystemExit) as stop:
        _command().main(["--lens", LENS, "--show"])
    assert stop.value.code == 2
