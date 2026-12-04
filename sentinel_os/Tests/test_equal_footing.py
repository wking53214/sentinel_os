"""Equal Footing Statement: built from the rows, signed, and recheckable.

No database: a statement is a function of recorded decision rows, a profile
and a signing key, so the rows here are built in memory the way the harness
records them, and the key pair is generated per test (no key is written in
this file).

Proved:
  - the statement says where the person's case sat, how the decision stood,
    and how earlier people on either side of them were treated;
  - it is as of the person's own row: later decisions do not change it;
  - anyone holding the rows, the profile and the pinned key can recheck it,
    and a removed or altered earlier decision, an altered own row, an edited
    figure, a forged signature, the wrong key or the wrong lens content all
    fail, each with a named problem;
  - a statement is refused for a decision that was not screened, cannot be
    compared, is unknown, or sits on a record that no longer rechecks;
  - the statement carries bands and counts, never anyone's raw figures.

Run: pytest Tests/test_equal_footing.py -q
"""
import copy
import json

import pytest

import equal_footing as ef
from regulatory_cassette_interface import DecisionMaterial
from regulatory_cassettes import binding_precedent as bp
from regulatory_cassettes.binding_precedent import BindingPrecedentLens
from twin_custody import generate_signing_keypair

PROFILE = {
    "factors": {
        "credit_score": {"direction": "higher", "bands": [620, 660, 700, 740]},
        "dti": {"direction": "lower", "bands": [28, 36, 43]},
    },
    "outcome_field": "decision",
    "favourable_values": ["approve"],
    "adverse_values": ["deny"],
    "on_break": "flag",
    "review_field": "precedent_review",
    "break_reasons": ["fraud_indicator"],
    "exception_reasons": ["compensating_assets", "policy_bar_lowered"],
    "bar_moving_reasons": ["policy_bar_lowered"],
    "pool_limit": 1000,
    "cited_precedents": 5,
    "counterparty_id": "acme_lending",
}
LENS_HASH = "a" * 64

STRONG = {"credit_score": 761, "dti": 21}
MIDDLE = {"credit_score": 683, "dti": 33}
WEAK = {"credit_score": 604, "dti": 47}


class Record:
    def __init__(self):
        self.rows = []
        self.lens = BindingPrecedentLens(
            name="mortgage_precedent", version="1.0", profile=copy.deepcopy(PROFILE),
            precedent_source=lambda limit: list(self.rows)[-limit:],
            regulation="ECOA / Regulation B (consistency of treatment)", authority="test")
        self.identity = self.lens.identity

    def decide(self, fields, decision, review=None):
        inputs = dict(fields)
        if review is not None:
            inputs["precedent_review"] = review
        material = DecisionMaterial(
            subject_id="app", domain="mortgage", reasons=(), input_fields=inputs,
            mismatched_fields=(), outcome={"decision": decision}, source="episode")
        self.rows.append({
            "current_hash": f"h{len(self.rows)}",
            "output": {"approved": True,
                       bp.OUTPUT_KEY: {self.identity: self.lens.annotate(material)}}})
        return self.rows[-1]["current_hash"]


@pytest.fixture
def keys():
    return generate_signing_keypair()          # (private, public), fresh per test


@pytest.fixture
def record():
    made = Record()
    made.decide(WEAK, "approve")                                             # h0
    made.decide(WEAK, "deny")                                                # h1 break
    made.decide(MIDDLE, "approve")                                           # h2
    made.decide(MIDDLE, "deny", {"reason": "fraud_indicator",
                                 "reviewer": "j.ortiz"})                     # h3 acknowledged
    made.decide(STRONG, "deny")                                              # h4 the person
    made.decide(STRONG, "approve")                                           # h5 later
    return made


def _build(record, keys, decision_hash="h4"):
    private, public = keys
    return ef.build_statement(record.rows, decision_hash, record.identity, PROFILE,
                              LENS_HASH, private, public)


def _verify(statement, record, keys, rows=None, lens_hash=LENS_HASH, public=None):
    return ef.verify_statement(statement, record.rows if rows is None else rows,
                               PROFILE, lens_hash, public or keys[1],
                               lens_identity=record.identity)


def test_statement_says_where_the_person_stood_and_how_others_were_treated(record, keys):
    statement = _build(record, keys)
    assert statement["statement_version"] == ef.STATEMENT_VERSION
    assert statement["lens_identity"] == record.identity
    assert statement["lens_content_hash"] == LENS_HASH
    assert statement["decision_hash"] == "h4"
    assert statement["footing"] == {
        "bands": {"credit_score": 4, "dti": 0}, "outcome": bp.OUTCOME_ADVERSE,
        "status": bp.STATUS_BREAK_UNEXPLAINED, "binding": False,
        "against": ["h0", "h2"], "against_count": 2}
    assert statement["why"].startswith("Adverse outcome for a case at credit_score band 4")
    earlier = statement["earlier_decisions"]
    assert earlier["compared"] == 4
    assert earlier["favourable_for_a_case_no_stronger"] == {bp.STATUS_CONSISTENT: 2}
    assert earlier["adverse_for_a_case_at_least_as_strong"] == {}
    assert statement["record_rechecked"] == {"ok": True, "decisions_replayed": 5}
    assert statement["signer_pub"] == keys[1]
    assert _verify(statement, record, keys) == {"ok": True, "problems": []}


def test_statement_for_the_weakest_case_counts_those_refused_above_it(record, keys):
    statement = _build(record, keys, "h0")
    assert statement["footing"]["status"] == bp.STATUS_CONSISTENT
    assert statement["earlier_decisions"]["compared"] == 0
    weak_again = record.decide(WEAK, "deny")
    statement = _build(record, keys, weak_again)
    earlier = statement["earlier_decisions"]
    assert earlier["favourable_for_a_case_no_stronger"] == {bp.STATUS_CONSISTENT: 1}
    assert earlier["adverse_for_a_case_at_least_as_strong"] == {
        f"{bp.STATUS_BREAK_ACKNOWLEDGED}:fraud_indicator": 1,
        bp.STATUS_BREAK_UNEXPLAINED: 2}


def test_statement_is_as_of_the_persons_own_row(record, keys):
    statement = _build(record, keys)
    record.decide(WEAK, "approve", {"reason": "policy_bar_lowered",
                                    "reviewer": "credit.committee"})
    assert _build(record, keys) == statement
    assert _verify(statement, record, keys)["ok"] is True
    assert _verify(statement, record, keys, rows=record.rows[:5])["ok"] is True


def test_statement_carries_bands_and_counts_never_raw_figures(record, keys):
    text = json.dumps(_build(record, keys), sort_keys=True)
    for raw in ("761", "683", "604", "j.ortiz"):
        assert raw not in text
    acknowledged = _build(record, keys, "h3")
    assert acknowledged["footing"]["reason"] == "fraud_indicator"
    assert acknowledged["footing"]["reviewer"] == "j.ortiz"


@pytest.mark.parametrize("removed", ["h0", "h1", "h2", "h3"])
def test_removing_any_earlier_decision_fails_the_recheck(record, keys, removed):
    # Every recorded entry seals how many decisions stood before it, so a
    # missing one is found even when the person's decision never cited it.
    statement = _build(record, keys)
    rows = [row for row in record.rows if row["current_hash"] != removed]
    [problem] = _verify(statement, record, keys, rows=rows)["problems"]
    assert problem.startswith("cannot be recomputed from the rows: the record does not recheck")


def test_altering_an_earlier_decision_fails_the_recheck(record, keys):
    statement = _build(record, keys)
    rows = copy.deepcopy(record.rows)
    rows[1]["output"][bp.OUTPUT_KEY][record.identity]["bands"]["dti"] = 2
    result = _verify(statement, record, keys, rows=rows)
    assert result["problems"] == [
        "'earlier_decisions' is not what the rows and the pinned values give"]


def test_altering_the_persons_own_row_fails_the_recheck(record, keys):
    statement = _build(record, keys)
    rows = copy.deepcopy(record.rows)
    rows[4]["output"][bp.OUTPUT_KEY][record.identity].update(
        status=bp.STATUS_CONSISTENT, binding=True, against=[], against_count=0)
    [problem] = _verify(statement, record, keys, rows=rows)["problems"]
    assert "the record does not recheck: h4" in problem


@pytest.mark.parametrize("edit", [
    lambda s: s["footing"].update(status=bp.STATUS_CONSISTENT),
    lambda s: s["earlier_decisions"].update(compared=3),
    lambda s: s["earlier_decisions"]["favourable_for_a_case_no_stronger"].update(consistent=0),
    lambda s: s.update(why="Consistent with the record."),
    lambda s: s.update(decision_hash="h5"),
    lambda s: s.update(extra="unsigned addition"),
])
def test_an_edited_statement_fails_on_signature_and_on_the_rows(record, keys, edit):
    statement = _build(record, keys)
    edit(statement)
    result = _verify(statement, record, keys)
    assert result["ok"] is False
    assert "signature does not verify under the pinned key" in result["problems"]
    assert len(result["problems"]) >= 2


def test_a_forged_signature_or_the_wrong_key_fails(record, keys):
    statement = _build(record, keys)
    other_private, other_public = generate_signing_keypair()

    forged = dict(statement)
    forged[ef.SIGNATURE_FIELD] = ef.sign(
        {k: v for k, v in statement.items() if k != ef.SIGNATURE_FIELD}, other_private)
    assert _verify(forged, record, keys)["problems"] == [
        "signature does not verify under the pinned key"]

    wrong_key = _verify(statement, record, keys, public=other_public)
    assert "signature does not verify under the pinned key" in wrong_key["problems"]
    assert "'signer_pub' is not what the rows and the pinned values give" in wrong_key["problems"]

    unreadable = _verify(statement, record, keys, public="not-a-key")
    assert unreadable["ok"] is False
    assert _verify({"decision_hash": "h4"}, record, keys) == {
        "ok": False, "problems": ["not a signed statement"]}


def test_the_wrong_lens_content_fails(record, keys):
    result = _verify(_build(record, keys), record, keys, lens_hash="b" * 64)
    assert "lens content hash is not the pinned one" in result["problems"]


def test_statement_is_refused_when_it_cannot_honestly_be_made(record, keys):
    with pytest.raises(ef.StatementError, match="no decision row"):
        _build(record, keys, "h99")

    record.rows.append({"current_hash": "h-unscreened", "output": {"approved": True}})
    with pytest.raises(ef.StatementError, match="was not screened by lens"):
        _build(record, keys, "h-unscreened")

    not_comparable = record.decide({"credit_score": 700}, "deny")
    with pytest.raises(ef.StatementError, match="not comparable"):
        _build(record, keys, not_comparable)

    broken = copy.deepcopy(record)
    broken.rows = [row for row in record.rows if row["current_hash"] != "h2"]
    with pytest.raises(ef.StatementError, match="does not recheck"):
        _build(broken, keys, "h4")


def test_statement_counts_earlier_decisions_that_were_not_compared(record, keys):
    assert _build(record, keys)["earlier_decisions"]["not_comparable"] == 0
    record.decide({"credit_score": 700}, "deny")
    later = record.decide(STRONG, "approve")
    statement = _build(record, keys, later)
    assert statement["earlier_decisions"]["not_comparable"] == 1
    assert statement["earlier_decisions"]["compared"] == 6
    assert _verify(statement, record, keys) == {"ok": True, "problems": []}


def test_statement_carries_the_reviewers_signature_for_the_reader_to_check(keys):
    reviewer_private, reviewer_public = generate_signing_keypair()
    profile = dict(copy.deepcopy(PROFILE), reviewers={"j.ortiz": reviewer_public})
    made = Record()
    made.lens._profile = profile
    made.decide(MIDDLE, "approve")
    bands, _ = bp.bands_for(STRONG, profile)
    denied = made.decide(STRONG, "deny", {
        "reason": "fraud_indicator", "reviewer": "j.ortiz",
        "signature": bp.sign_review(made.identity, "app", bands, bp.OUTCOME_ADVERSE,
                                    "fraud_indicator", "j.ortiz", reviewer_private)})
    statement = ef.build_statement(made.rows, denied, made.identity, profile, LENS_HASH, *keys)
    footing = statement["footing"]
    assert footing["status"] == bp.STATUS_BREAK_ACKNOWLEDGED and footing["subject"] == "app"
    assert ef.verify_signature(
        bp.review_payload(made.identity, footing["subject"], footing["bands"],
                          footing["outcome"], footing["reason"], footing["reviewer"]),
        footing["review_signature"], reviewer_public) is True
    assert ef.verify_statement(statement, made.rows, profile, LENS_HASH, keys[1],
                               lens_identity=made.identity)["ok"] is True


def test_pool_digest_is_a_full_sha256_and_moves_with_any_entry(record):
    pool = bp.precedents_from_rows(record.rows, record.identity)
    digest = ef.pool_digest(pool)
    assert len(digest) == 64
    changed = copy.deepcopy(pool)
    changed[0]["binding"] = not changed[0]["binding"]
    assert ef.pool_digest(changed) != digest
    assert ef.pool_digest(pool[1:]) != digest
    assert ef.pool_digest(list(reversed(pool))) != digest
