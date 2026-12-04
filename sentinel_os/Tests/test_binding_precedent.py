"""Binding Precedent lens: the rule, the lens, and the replay.

These tests need no database. The rule is a pure function of the declared
profile, one decision, and the entries recorded before it, so every case
here is a list of rows built in memory.

What is proved:
  - the profile is validated in full and refused when malformed;
  - a decision is banded, classified and compared exactly as declared;
  - an adverse outcome for a case at least as strong as a binding
    favourable precedent is a break, and a favourable outcome for a case
    no stronger than a binding adverse precedent is an exception;
  - only consistent decisions and acknowledged bar-moving exceptions bind,
    so one unexplained decision cannot move the bar;
  - the lens reports each departure as a finding and stays silent otherwise;
  - recheck_rows recomputes every recorded entry and names any row that no
    longer follows from the rows before it;
  - the lens is not registered for any worker to insert;
  - the pool, the identity and a reviewer's signature are scoped to the
    profile's counterparty, so two counterparties sharing one ledger under
    the same lens name and version hold two separate pools.

Run: pytest Tests/test_binding_precedent.py -q
"""
import copy
import json

import pytest

from regulatory_cassette_interface import (
    ACTION_BLOCK,
    ACTION_FLAG,
    DecisionMaterial,
    RegulatoryValidationError,
    validate_regulatory_cassette,
)
from regulatory_cassettes import LENSES
from regulatory_cassettes import binding_precedent as bp
from regulatory_cassettes.binding_precedent import BindingPrecedentLens
from twin_custody import generate_signing_keypair

PROFILE = {
    "factors": {
        "credit_score": {"direction": "higher", "bands": [620, 660, 700, 740]},
        "dti": {"direction": "lower", "bands": [28, 36, 43]},
        "ltv": {"direction": "lower", "bands": [80, 90, 95]},
    },
    "outcome_field": "decision",
    "favourable_values": ["approve"],
    "adverse_values": ["deny"],
    "on_break": "flag",
    "review_field": "precedent_review",
    "break_reasons": ["fraud_indicator", "unverifiable_income"],
    "exception_reasons": ["compensating_assets", "policy_bar_lowered"],
    "bar_moving_reasons": ["policy_bar_lowered"],
    "pool_limit": 1000,
    "cited_precedents": 5,
    "counterparty_id": "acme_lending",
}

STRONG = {"credit_score": 760, "dti": 20, "ltv": 70}
MIDDLE = {"credit_score": 680, "dti": 34, "ltv": 85}
WEAK = {"credit_score": 600, "dti": 48, "ltv": 97}
MIXED = {"credit_score": 760, "dti": 48, "ltv": 85}   # stronger and weaker than MIDDLE


class Book:
    """A lens over an in-memory list of rows, recorded the way the harness
    records them: the lens's entry under output.live_lenses[identity]."""

    def __init__(self, profile=None, version="1.0"):
        self.rows = []
        self.reads = 0
        self.lens = BindingPrecedentLens(
            name="mortgage_precedent", version=version,
            profile=copy.deepcopy(profile or PROFILE),
            precedent_source=self._read,
            regulation="ECOA / Regulation B (consistency of treatment)",
            authority="test",
        )

    def _read(self, limit):
        self.reads += 1
        return list(self.rows)[-limit:]

    def material(self, fields, decision, review=None, subject="app"):
        inputs = dict(fields)
        if review is not None:
            inputs["precedent_review"] = review
        return DecisionMaterial(
            subject_id=subject, domain="mortgage", reasons=(), input_fields=inputs,
            mismatched_fields=(), outcome={"decision": decision}, source="episode")

    def decide(self, fields, decision, review=None):
        """Annotate and record, as a flag-mode decision is recorded."""
        entry = self.lens.annotate(self.material(fields, decision, review))
        row = {"current_hash": f"h{len(self.rows)}",
               "output": {"approved": True, bp.OUTPUT_KEY: {self.lens.identity: entry}}}
        self.rows.append(row)
        return entry


# --- profile -----------------------------------------------------------------

def test_reference_profile_is_valid_and_hashable():
    book = Book()
    assert bp.profile_violations(PROFILE) == []
    snapshot = validate_regulatory_cassette(book.lens)
    assert snapshot["profile"] == PROFILE
    assert snapshot["checks"] == [bp.CHECK_NAME]
    assert book.lens.identity == "regulatory:acme_lending/mortgage_precedent:1.0"
    json.dumps(snapshot, sort_keys=True)


@pytest.mark.parametrize("mutate, expected", [
    (lambda p: p.pop("factors"), "missing 'factors'"),
    (lambda p: p.update(factors={}), "non-empty mapping"),
    (lambda p: p["factors"]["dti"].update(direction="sideways"), "direction must be"),
    (lambda p: p["factors"]["dti"].update(bands=[36, 28]), "strictly"),
    (lambda p: p["factors"]["dti"].update(bands=[]), "strictly"),
    (lambda p: p["factors"]["dti"].update(bands=[True]), "strictly"),
    (lambda p: p.update(adverse_values=["approve"]), "both favourable and adverse"),
    (lambda p: p.update(favourable_values=[]), "at least one value"),
    (lambda p: p.update(break_reasons=[]), "at least one reason"),
    (lambda p: p.update(bar_moving_reasons=["because"]), "must also be an exception_reason"),
    (lambda p: p.update(on_break="adjust"), "on_break must be"),
    (lambda p: p.update(outcome_field=" "), "outcome_field must be"),
    (lambda p: p.update(pool_limit=0), "pool_limit must be"),
    (lambda p: p.update(cited_precedents=True), "cited_precedents must be"),
    (lambda p: p.update(baseline_bar=[{"dti": 1}]), "exactly the declared factors"),
    (lambda p: p.update(baseline_bar="none"), "baseline_bar must be a list"),
])
def test_malformed_profile_is_refused(mutate, expected):
    profile = copy.deepcopy(PROFILE)
    mutate(profile)
    violations = bp.profile_violations(profile)
    assert any(expected in v for v in violations), violations
    with pytest.raises(RegulatoryValidationError):
        validate_regulatory_cassette(Book(profile).lens)


def test_profile_that_is_not_a_mapping_is_refused():
    assert bp.profile_violations(["factors"]) == ["profile must be a dict, got list"]


# --- banding and outcome -----------------------------------------------------

def test_banding_follows_the_declared_cut_points():
    assert bp.bands_for(STRONG, PROFILE) == ({"credit_score": 4, "dti": 0, "ltv": 0}, None)
    assert bp.bands_for(WEAK, PROFILE) == ({"credit_score": 0, "dti": 3, "ltv": 3}, None)
    # a value on a cut point belongs to the band above it
    on_cut = {"credit_score": 700, "dti": 36, "ltv": 80}
    assert bp.bands_for(on_cut, PROFILE)[0] == {"credit_score": 3, "dti": 2, "ltv": 1}


@pytest.mark.parametrize("fields, missing", [
    ({"credit_score": 700, "dti": 30}, "ltv"),
    ({"credit_score": "700", "dti": 30, "ltv": 80}, "credit_score"),
    ({"credit_score": 700, "dti": True, "ltv": 80}, "dti"),
])
def test_a_case_without_every_factor_is_not_banded(fields, missing):
    assert bp.bands_for(fields, PROFILE) == (None, f"missing_factor:{missing}")


def test_outcome_is_recognised_only_from_the_declared_values():
    assert bp.outcome_of({"decision": "approve"}, PROFILE) == bp.OUTCOME_FAVOURABLE
    assert bp.outcome_of({"decision": "deny"}, PROFILE) == bp.OUTCOME_ADVERSE
    assert bp.outcome_of({"decision": "refer"}, PROFILE) is None
    assert bp.outcome_of({}, PROFILE) is None
    truthy = dict(PROFILE, favourable_values=[True], adverse_values=[False])
    assert bp.outcome_of({"decision": True}, truthy) == bp.OUTCOME_FAVOURABLE
    assert bp.outcome_of({"decision": 1}, truthy) is None


# --- the rule ----------------------------------------------------------------

def test_first_decision_and_unrelated_decisions_are_consistent():
    book = Book()
    first = book.decide(MIDDLE, "approve")
    assert first["status"] == bp.STATUS_CONSISTENT and first["binding"] is True
    assert first["pool_size"] == 0 and first["against"] == []
    # stronger on one factor and weaker on another: the record does not speak
    mixed = book.decide(MIXED, "deny")
    assert mixed["status"] == bp.STATUS_CONSISTENT and mixed["pool_size"] == 1


def test_adverse_outcome_for_a_stronger_case_is_a_break():
    book = Book()
    book.decide(MIDDLE, "approve")
    entry = book.decide(STRONG, "deny")
    assert entry["status"] == bp.STATUS_BREAK_UNEXPLAINED
    assert entry["binding"] is False
    assert entry["against"] == ["h0"] and entry["against_count"] == 1
    assert "reason" not in entry


def test_an_equally_strong_case_is_held_to_the_precedent():
    book = Book()
    book.decide(MIDDLE, "approve")
    same_bands = {"credit_score": 665, "dti": 35.9, "ltv": 89}
    assert book.decide(same_bands, "deny")["status"] == bp.STATUS_BREAK_UNEXPLAINED


def test_break_is_acknowledged_only_with_a_listed_reason_and_a_named_reviewer():
    for review, status in [
        ({"reason": "fraud_indicator", "reviewer": "j.ortiz"}, bp.STATUS_BREAK_ACKNOWLEDGED),
        ({"reason": "did not like it", "reviewer": "j.ortiz"}, bp.STATUS_BREAK_UNEXPLAINED),
        ({"reason": "fraud_indicator", "reviewer": "  "}, bp.STATUS_BREAK_UNEXPLAINED),
        ({"reason": "fraud_indicator"}, bp.STATUS_BREAK_UNEXPLAINED),
        ({"reason": "compensating_assets", "reviewer": "j.ortiz"}, bp.STATUS_BREAK_UNEXPLAINED),
        ("fraud_indicator", bp.STATUS_BREAK_UNEXPLAINED),
    ]:
        book = Book()
        book.decide(MIDDLE, "approve")
        entry = book.decide(STRONG, "deny", review)
        assert entry["status"] == status, review
        assert entry["binding"] is False
    acknowledged = Book()
    acknowledged.decide(MIDDLE, "approve")
    entry = acknowledged.decide(STRONG, "deny",
                                {"reason": "fraud_indicator", "reviewer": " j.ortiz "})
    assert (entry["reason"], entry["reviewer"]) == ("fraud_indicator", "j.ortiz")


def test_favourable_outcome_for_a_weaker_case_is_an_exception():
    book = Book()
    book.decide(MIDDLE, "deny")
    entry = book.decide(WEAK, "approve")
    assert entry["status"] == bp.STATUS_EXCEPTION_UNEXPLAINED
    assert entry["binding"] is False and entry["against"] == ["h0"]


def test_following_a_favourable_precedent_is_never_an_exception():
    book = Book()
    book.decide(MIDDLE, "deny")                                   # h0 binding adverse
    book.decide(WEAK, "approve",
                {"reason": "policy_bar_lowered", "reviewer": "credit.committee"})
    entry = book.decide(WEAK, "approve")
    assert entry["status"] == bp.STATUS_CONSISTENT


def test_only_a_bar_moving_exception_becomes_precedent():
    one_off = Book()
    one_off.decide(MIDDLE, "deny")
    entry = one_off.decide(WEAK, "approve",
                           {"reason": "compensating_assets", "reviewer": "j.ortiz"})
    assert entry["status"] == bp.STATUS_EXCEPTION_ACKNOWLEDGED and entry["binding"] is False
    # the next identical applicant is not owed the one-off
    assert one_off.decide(WEAK, "deny")["status"] == bp.STATUS_CONSISTENT

    moved = Book()
    moved.decide(MIDDLE, "deny")
    entry = moved.decide(WEAK, "approve",
                         {"reason": "policy_bar_lowered", "reviewer": "credit.committee"})
    assert entry["status"] == bp.STATUS_EXCEPTION_ACKNOWLEDGED and entry["binding"] is True
    # the bar moved on the record: the next identical applicant is owed it
    owed = moved.decide(WEAK, "deny")
    assert owed["status"] == bp.STATUS_BREAK_UNEXPLAINED and owed["against"] == ["h1"]


def test_one_unexplained_decision_cannot_move_the_bar():
    # An unexplained break does not raise the bar: a later weaker approval
    # is not an exception to it.
    book = Book()
    book.decide(MIDDLE, "approve")
    assert book.decide(STRONG, "deny")["status"] == bp.STATUS_BREAK_UNEXPLAINED
    assert book.decide(MIDDLE, "approve")["status"] == bp.STATUS_CONSISTENT

    # An unexplained exception does not lower the bar: a later denial of a
    # stronger case is not a break of it.
    book = Book()
    book.decide(MIDDLE, "deny")
    assert book.decide(WEAK, "approve")["status"] == bp.STATUS_EXCEPTION_UNEXPLAINED
    assert book.decide(WEAK, "deny")["status"] == bp.STATUS_CONSISTENT


def test_cited_precedents_are_capped_and_the_full_count_is_kept():
    profile = dict(copy.deepcopy(PROFILE), cited_precedents=2)
    book = Book(profile)
    for _ in range(4):
        book.decide(MIDDLE, "approve")
    entry = book.decide(STRONG, "deny")
    assert entry["against"] == ["h0", "h1"] and entry["against_count"] == 4


def test_declared_baseline_bar_binds_before_any_decision_exists():
    baseline = [{"credit_score": 3, "dti": 1, "ltv": 1}]
    book = Book(dict(copy.deepcopy(PROFILE), baseline_bar=baseline))
    above = book.decide(STRONG, "deny")
    assert above["status"] == bp.STATUS_BREAK_UNEXPLAINED and above["against"] == ["baseline:0"]
    below = book.decide(WEAK, "approve")
    assert below["status"] == bp.STATUS_EXCEPTION_UNEXPLAINED
    assert below["against"] == [bp.BASELINE_UNMET]
    assert book.decide(STRONG, "approve")["status"] == bp.STATUS_CONSISTENT
    assert book.decide(WEAK, "deny")["status"] == bp.STATUS_CONSISTENT


def test_a_case_that_cannot_be_compared_is_recorded_as_such_and_never_binds():
    book = Book()
    book.decide(MIDDLE, "approve")
    no_factor = book.decide({"credit_score": 700}, "deny")
    assert no_factor == {"status": bp.STATUS_NOT_COMPARABLE, "binding": False,
                         "not_comparable_because": "missing_factor:dti", "pool_size": 1}
    referred = book.decide(STRONG, "refer")
    assert referred["not_comparable_because"] == "outcome_unrecognised"
    assert referred["pool_size"] == 1          # the not-comparable row is not in the pool
    assert len(bp.precedents_from_rows(book.rows, book.lens.identity)) == 1


# --- the lens ----------------------------------------------------------------

def test_pool_is_scoped_to_the_lens_identity():
    v1, v2 = Book(version="1.0"), Book(version="2.0")
    v1.decide(MIDDLE, "approve")
    v2.rows = v1.rows                       # v2 reads the same ledger rows
    assert v2.decide(STRONG, "deny")["status"] == bp.STATUS_CONSISTENT
    assert v1.decide(STRONG, "deny")["status"] == bp.STATUS_BREAK_UNEXPLAINED


def _other_counterparty(profile=None):
    return dict(copy.deepcopy(profile or PROFILE), counterparty_id="other_bank")


def test_pool_is_scoped_to_the_counterparty():
    acme, other = Book(), Book(_other_counterparty())
    assert acme.lens.identity != other.lens.identity
    assert bp.counterparty_of(other.lens.identity) == "other_bank"
    acme.decide(MIDDLE, "approve")
    other.rows = acme.rows                  # one ledger, same lens name and version
    assert other.decide(STRONG, "deny")["status"] == bp.STATUS_CONSISTENT
    assert acme.decide(STRONG, "deny")["status"] == bp.STATUS_BREAK_UNEXPLAINED
    assert [p["hash"] for p in bp.precedents_from_rows(acme.rows, acme.lens.identity)] == [
        "h0", "h2"]
    assert [p["hash"] for p in bp.precedents_from_rows(acme.rows, other.lens.identity)] == [
        "h1"]


@pytest.mark.parametrize("value", [None, "", " acme", "acme:x", "acme/x", 7])
def test_profile_must_name_a_usable_counterparty(value):
    profile = copy.deepcopy(PROFILE)
    if value is None:
        del profile["counterparty_id"]
    else:
        profile["counterparty_id"] = value
    assert any("counterparty_id" in v for v in bp.profile_violations(profile))
    with pytest.raises(RegulatoryValidationError):
        validate_regulatory_cassette(Book(profile).lens)
    assert bp.counterparty_of(Book(profile).lens.identity) is None


def test_a_review_signed_for_one_counterparty_is_refused_by_another(roster):
    profile, private = roster
    acme, other = Book(profile), Book(_other_counterparty(profile))
    other.decide(MIDDLE, "approve")
    entry = other.decide(STRONG, "deny", _signed(acme, private))
    assert entry["status"] == bp.STATUS_BREAK_UNEXPLAINED
    assert entry["review_refused"] == bp.REJECTED_SIGNATURE


def test_recheck_refuses_an_identity_that_is_not_the_profiles_counterparty():
    book = Book()
    book.decide(MIDDLE, "approve")
    for identity in (Book(_other_counterparty()).lens.identity, "regulatory:mortgage_precedent:1.0"):
        with pytest.raises(ValueError, match="counterparty_id"):
            bp.recheck_rows(book.rows, identity, PROFILE)
    assert bp.recheck_rows(book.rows, book.lens.identity, PROFILE)["ok"] is True


def test_lens_is_silent_on_consistent_and_not_comparable_decisions():
    book = Book()
    assert book.lens.review(book.material(MIDDLE, "approve")) == []
    assert len(book.lens.review(book.material({"dti": 10}, "deny"))) == 1


@pytest.mark.parametrize("fields, decision, cause", [
    ({"credit_score": 700, "dti": 30}, "deny", "missing_factor:ltv"),
    ({"credit_score": 700, "dti": 30}, "approve", "missing_factor:ltv"),
    (STRONG, "refer", "outcome_unrecognised"),
])
def test_a_decision_that_cannot_be_compared_is_a_finding(fields, decision, cause):
    book = Book()
    book.decide(MIDDLE, "approve")
    [finding] = book.lens.review(book.material(fields, decision, subject="app-9"))
    assert finding.check == bp.CHECK_NAME and finding.subject_id == "app-9"
    assert finding.classification == "precedent_not_comparable"
    assert finding.action == ACTION_FLAG                      # the default
    assert finding.evidence["not_comparable_because"] == cause
    assert cause in finding.evidence["why"]
    json.dumps(finding.as_dict(), sort_keys=True)


def test_profile_chooses_what_a_not_comparable_decision_does():
    profile = dict(copy.deepcopy(PROFILE), on_not_comparable="block")
    assert bp.profile_violations(profile) == []
    book = Book(profile)
    [finding] = book.lens.review(book.material({"dti": 10}, "deny"))
    assert finding.action == ACTION_BLOCK
    bad = dict(copy.deepcopy(PROFILE), on_not_comparable="ignore")
    assert any("on_not_comparable must be" in v for v in bp.profile_violations(bad))


def test_comparability_reports_the_share_that_was_walked_past():
    book = Book()
    assert bp.comparability(book.rows, book.lens.identity) == {
        "screened": 0, "compared": 0, "not_comparable": 0,
        "not_comparable_share": 0.0, "by_cause": {}}
    book.decide(MIDDLE, "approve")
    book.decide(STRONG, "approve")
    book.decide({"credit_score": 700, "dti": 30}, "deny")
    book.decide({"credit_score": 700}, "deny")
    book.decide(STRONG, "refer")
    book.rows.append({"current_hash": "other", "output": {"approved": True}})   # not screened
    assert bp.comparability(book.rows, book.lens.identity) == {
        "screened": 5, "compared": 2, "not_comparable": 3, "not_comparable_share": 0.6,
        "by_cause": {"missing_factor:dti": 1, "missing_factor:ltv": 1,
                     "outcome_unrecognised": 1}}


def test_unexplained_break_is_reported_with_the_declared_action():
    for on_break, action in (("flag", ACTION_FLAG), ("block", ACTION_BLOCK)):
        book = Book(dict(copy.deepcopy(PROFILE), on_break=on_break))
        book.decide(MIDDLE, "approve")
        [finding] = book.lens.review(book.material(STRONG, "deny", subject="app-7"))
        assert finding.action == action
        assert finding.check == bp.CHECK_NAME
        assert finding.subject_id == "app-7"
        assert finding.classification == "precedent_break_unexplained"
        assert finding.evidence["against"] == ["h0"]
        assert finding.evidence["cited_precedents"] == [
            {"precedent_hash": "h0", "bands": {"credit_score": 2, "dti": 1, "ltv": 1}}]
        assert finding.evidence["own_bands"] == {"credit_score": 4, "dti": 0, "ltv": 0}
        assert "at least as strong" in finding.evidence["why"]
        json.dumps(finding.as_dict(), sort_keys=True)


def test_acknowledged_departures_are_flagged_never_blocked():
    book = Book(dict(copy.deepcopy(PROFILE), on_break="block"))
    book.decide(MIDDLE, "approve")
    review = {"reason": "unverifiable_income", "reviewer": "j.ortiz"}
    [finding] = book.lens.review(book.material(STRONG, "deny", review))
    assert finding.action == ACTION_FLAG
    assert finding.classification == "precedent_break_acknowledged"
    assert finding.evidence["reason"] == "unverifiable_income"
    assert finding.evidence["reviewer"] == "j.ortiz"

    book = Book(dict(copy.deepcopy(PROFILE), on_break="block"))
    book.decide(MIDDLE, "deny")
    [finding] = book.lens.review(book.material(WEAK, "approve"))
    assert finding.action == ACTION_FLAG
    assert finding.classification == "precedent_exception_unexplained"
    assert "no stronger" in finding.evidence["why"]


def test_review_and_annotate_only_read():
    book = Book()
    book.decide(MIDDLE, "approve")
    before = copy.deepcopy(book.rows)
    reads = book.reads
    material = book.material(STRONG, "deny")
    book.lens.review(material)
    book.lens.annotate(material)
    assert book.rows == before
    assert book.reads == reads + 2
    assert "precedent_review" not in material.input_fields


def test_why_text_uses_only_the_bands():
    book = Book(dict(copy.deepcopy(PROFILE),
                     baseline_bar=[{"credit_score": 3, "dti": 1, "ltv": 1}]))
    [above] = book.lens.review(book.material(STRONG, "deny"))
    assert above.evidence["why"] == (
        "Adverse outcome for a case at credit_score band 4, dti band 0, ltv band 0, "
        "which meets the declared baseline bar on every declared factor.")
    [below] = book.lens.review(book.material(WEAK, "approve"))
    assert "does not meet the declared baseline bar" in below.evidence["why"]
    consistent = bp.evaluate({"credit_score": 4, "dti": 0, "ltv": 0}, bp.OUTCOME_FAVOURABLE,
                             None, [], PROFILE)
    assert bp.why_text(consistent, [], PROFILE).startswith("Consistent with 0 earlier")


def test_ledger_rows_source_replays_the_ledger_oldest_first():
    class Ledger:
        def get_decisions(self, limit=100):
            self.limit = limit
            return [{"current_hash": "new"}, {"current_hash": "old"}]

    ledger = Ledger()
    rows = bp.ledger_rows_source(ledger)(7)
    assert [r["current_hash"] for r in rows] == ["old", "new"] and ledger.limit == 7


# --- the replay --------------------------------------------------------------

def _history():
    book = Book()
    book.decide(MIDDLE, "approve")                                           # h0
    book.decide(STRONG, "deny")                                              # h1 break
    book.decide(STRONG, "deny",
                {"reason": "fraud_indicator", "reviewer": "j.ortiz"})         # h2 acknowledged
    book.decide(WEAK, "deny")                                                # h3
    book.decide(WEAK, "approve",
                {"reason": "policy_bar_lowered", "reviewer": "credit.committee"})  # h4 moves bar
    book.decide(WEAK, "approve")                                             # h5 follows h4
    book.decide({"credit_score": 700}, "deny")                               # h6 not comparable
    return book


def test_recheck_agrees_with_an_untouched_record():
    book = _history()
    result = bp.recheck_rows(book.rows, book.lens.identity, PROFILE)
    assert result == {"ok": True, "checked": 6, "mismatches": []}


def test_recheck_names_the_row_left_standing_when_a_precedent_is_removed():
    book = _history()
    rows = [r for r in book.rows if r["current_hash"] != "h0"]
    result = bp.recheck_rows(rows, book.lens.identity, PROFILE)
    assert result["ok"] is False
    first = result["mismatches"][0]
    assert first["hash"] == "h1"
    assert first["recorded"]["status"] == bp.STATUS_BREAK_UNEXPLAINED
    assert first["recomputed"]["status"] == bp.STATUS_CONSISTENT


@pytest.mark.parametrize("target, change, fields", [
    ("h1", {"status": bp.STATUS_CONSISTENT, "binding": True}, ["binding", "status"]),
    ("h1", {"against": [], "against_count": 0}, ["against", "against_count"]),
    ("h4", {"binding": False}, ["binding"]),
    ("h5", {"pool_size": 0}, ["pool_size"]),
])
def test_recheck_names_an_entry_that_was_rewritten(target, change, fields):
    book = _history()
    rows = copy.deepcopy(book.rows)
    row = next(r for r in rows if r["current_hash"] == target)
    row["output"][bp.OUTPUT_KEY][book.lens.identity].update(change)
    result = bp.recheck_rows(rows, book.lens.identity, PROFILE)
    assert result["ok"] is False
    assert {"hash": target, "fields": fields} == {
        k: result["mismatches"][0][k] for k in ("hash", "fields")}


def test_recheck_trusts_recorded_facts_and_checks_what_follows_from_them():
    book = _history()
    rows = copy.deepcopy(book.rows)
    entry = rows[0]["output"][bp.OUTPUT_KEY][book.lens.identity]
    # A rewritten fact that changes nothing downstream is not this check's
    # to find: the row's own hash is what seals the fact.
    entry["bands"] = {"credit_score": 3, "dti": 1, "ltv": 1}
    assert bp.recheck_rows(rows, book.lens.identity, PROFILE)["ok"] is True
    # A rewritten fact that changes what later rows owed is found there.
    entry["outcome"] = bp.OUTCOME_ADVERSE
    result = bp.recheck_rows(rows, book.lens.identity, PROFILE)
    assert result["ok"] is False and result["mismatches"][0]["hash"] == "h1"


# --- who may acknowledge -----------------------------------------------------

REVIEWER = "underwriter:j.ortiz"


@pytest.fixture
def roster():
    """A profile that declares one reviewer, and that reviewer's private key.
    The pair is generated per test; no key is written in this file."""
    private, public = generate_signing_keypair()
    return dict(copy.deepcopy(PROFILE), reviewers={REVIEWER: public}), private


def _signed(book, private, fields=STRONG, decision="deny", reason="fraud_indicator",
            subject="app", identity=None):
    bands, _ = bp.bands_for(fields, PROFILE)
    return {"reason": reason, "reviewer": REVIEWER,
            "signature": bp.sign_review(
                identity or book.lens.identity, subject, bands,
                bp.outcome_of({"decision": decision}, PROFILE), reason, REVIEWER, private)}


def test_roster_is_part_of_the_validated_profile(roster):
    profile, _ = roster
    assert bp.profile_violations(profile) == []
    validate_regulatory_cassette(Book(profile).lens)
    for bad, expected in [
        (dict(profile, reviewers=[REVIEWER]), "must be a mapping"),
        (dict(profile, reviewers={REVIEWER: "not a key"}), "base64 Ed25519 public key"),
        (dict(profile, reviewers={REVIEWER: 7}), "base64 Ed25519 public key"),
        (dict(profile, reviewers={" ": profile["reviewers"][REVIEWER]}), "non-empty, trimmed"),
    ]:
        assert any(expected in v for v in bp.profile_violations(bad)), expected


def test_a_profile_that_blocks_must_say_who_may_lift_the_block(roster):
    profile, _ = roster
    assert bp.profile_violations(dict(profile, on_break="block")) == []
    unnamed = dict(copy.deepcopy(PROFILE), on_break="block")
    assert any("requires declared reviewers" in v for v in bp.profile_violations(unnamed))
    with pytest.raises(RegulatoryValidationError):
        validate_regulatory_cassette(Book(unnamed).lens)


def test_signed_review_acknowledges_and_is_recorded_with_its_signature(roster):
    profile, private = roster
    book = Book(profile)
    book.decide(MIDDLE, "approve")
    review = _signed(book, private)
    entry = book.decide(STRONG, "deny", review)
    assert entry["status"] == bp.STATUS_BREAK_ACKNOWLEDGED
    assert entry["reviewer"] == REVIEWER and entry["subject"] == "app"
    assert entry["review_signature"] == review["signature"]
    assert "review_refused" not in entry


def test_a_name_and_a_reason_are_not_enough_once_reviewers_are_declared(roster):
    profile, private = roster
    other_private, _ = generate_signing_keypair()
    cases = [
        ({"reason": "fraud_indicator", "reviewer": REVIEWER}, bp.REJECTED_UNSIGNED),
        ({"reason": "fraud_indicator", "reviewer": REVIEWER, "signature": ""},
         bp.REJECTED_UNSIGNED),
        ({"reason": "fraud_indicator", "reviewer": REVIEWER, "signature": "AAAA"},
         bp.REJECTED_SIGNATURE),
        ({"reason": "fraud_indicator", "reviewer": REVIEWER, "signature": "not base64 !"},
         bp.REJECTED_SIGNATURE),
        ({"reason": "fraud_indicator", "reviewer": "someone.else", "signature": "AAAA"},
         bp.REJECTED_REVIEWER),
        ({"reason": "fraud_indicator", "signature": "AAAA"}, bp.REJECTED_REVIEWER),
        ({"reason": "did not like it", "reviewer": REVIEWER}, bp.REJECTED_REASON),
    ]
    probe = Book(profile)
    forgeries = [
        _signed(probe, other_private),                               # another key
        _signed(probe, private, subject="another-case"),             # another case
        _signed(probe, private, fields=MIDDLE),                      # other facts
        _signed(probe, private, decision="approve"),                 # other outcome
        _signed(probe, private, identity="regulatory:mortgage_precedent:9.9"),
        dict(_signed(probe, private, reason="unverifiable_income"), reason="fraud_indicator"),
    ]
    cases += [(forged, bp.REJECTED_SIGNATURE) for forged in forgeries]
    for review, refused in cases:
        book = Book(profile)
        book.decide(MIDDLE, "approve")
        entry = book.decide(STRONG, "deny", review)
        assert entry["status"] == bp.STATUS_BREAK_UNEXPLAINED, review
        assert entry["review_refused"] == refused, review
        assert "reviewer" not in entry and "review_signature" not in entry


def test_block_is_lifted_only_by_the_reviewers_signature(roster):
    profile, private = roster
    book = Book(dict(profile, on_break="block"))
    book.decide(MIDDLE, "approve")
    named_only = {"reason": "fraud_indicator", "reviewer": REVIEWER}
    [finding] = book.lens.review(book.material(STRONG, "deny", named_only))
    assert finding.action == ACTION_BLOCK
    assert finding.evidence["review_refused"] == bp.REJECTED_UNSIGNED
    [finding] = book.lens.review(book.material(STRONG, "deny", _signed(book, private)))
    assert finding.action == ACTION_FLAG
    assert finding.classification == "precedent_break_acknowledged"
    assert finding.evidence["review_signature"]


def test_signed_exception_can_move_the_bar_and_an_unsigned_one_cannot(roster):
    profile, private = roster
    book = Book(profile)
    book.decide(MIDDLE, "deny")
    unsigned = book.decide(WEAK, "approve",
                           {"reason": "policy_bar_lowered", "reviewer": REVIEWER})
    assert unsigned["status"] == bp.STATUS_EXCEPTION_UNEXPLAINED and unsigned["binding"] is False
    signed = book.decide(WEAK, "approve", _signed(book, private, fields=WEAK,
                                                  decision="approve",
                                                  reason="policy_bar_lowered"))
    assert signed["status"] == bp.STATUS_EXCEPTION_ACKNOWLEDGED and signed["binding"] is True


def test_replay_checks_the_reviewers_signature_from_the_row_alone(roster):
    profile, private = roster
    other_private, _ = generate_signing_keypair()
    book = Book(profile)
    book.decide(MIDDLE, "approve")
    book.decide(STRONG, "deny", _signed(book, private))
    book.decide(STRONG, "deny")
    assert bp.recheck_rows(book.rows, book.lens.identity, profile)["ok"] is True

    def forged(change):
        rows = copy.deepcopy(book.rows)
        change(rows)
        return bp.recheck_rows(rows, book.lens.identity, profile)

    def entry_of(rows, index):
        return rows[index]["output"][bp.OUTPUT_KEY][book.lens.identity]

    # an operator writes "acknowledged" onto a break nobody signed for
    written = forged(lambda rows: entry_of(rows, 2).update(
        status=bp.STATUS_BREAK_ACKNOWLEDGED, reason="fraud_indicator", reviewer=REVIEWER))
    assert written["ok"] is False and written["mismatches"][0]["hash"] == "h2"
    # ... or signs it with a key that is not the reviewer's
    self_signed = forged(lambda rows: entry_of(rows, 2).update(
        status=bp.STATUS_BREAK_ACKNOWLEDGED, reason="fraud_indicator", reviewer=REVIEWER,
        subject="app", review_signature=_signed(book, other_private)["signature"]))
    assert self_signed["ok"] is False
    # ... or changes the reason on a break that was honestly signed
    assert forged(lambda rows: entry_of(rows, 1).update(
        reason="unverifiable_income"))["ok"] is False
    assert forged(lambda rows: entry_of(rows, 1).pop("review_signature"))["ok"] is False


def test_without_a_roster_the_reviewer_is_a_name_and_the_entry_says_so():
    book = Book()
    book.decide(MIDDLE, "approve")
    entry = book.decide(STRONG, "deny", {"reason": "fraud_indicator", "reviewer": "j.ortiz"})
    assert entry["status"] == bp.STATUS_BREAK_ACKNOWLEDGED
    assert "review_signature" not in entry and "subject" not in entry


# --- the index ---------------------------------------------------------------

def _stream(count):
    """A long, deterministic run with every kind of decision in it: no chance,
    no clock. Roughly one decision in seven goes against a simple rule, and
    some of those carry a review."""
    reviews = [None, None,
               {"reason": "fraud_indicator", "reviewer": "j.ortiz"},
               {"reason": "compensating_assets", "reviewer": "j.ortiz"},
               {"reason": "policy_bar_lowered", "reviewer": "credit.committee"}]
    for i in range(count):
        fields = {"credit_score": 590 + (i * 53) % 200, "dti": 18 + (i * 17) % 32,
                  "ltv": 62 + (i * 29) % 38}
        qualifies = fields["credit_score"] >= 660 and fields["dti"] < 36 and fields["ltv"] < 90
        if i % 7 == 3:
            qualifies = not qualifies
        yield fields, ("approve" if qualifies else "deny"), reviews[(i * 3) % len(reviews)]


@pytest.mark.parametrize("baseline", [[], [{"credit_score": 2, "dti": 1, "ltv": 1}]])
def test_index_gives_exactly_the_entry_the_plain_rule_gives(baseline):
    profile = dict(copy.deepcopy(PROFILE), baseline_bar=baseline)
    book = Book(profile)
    statuses = set()
    for fields, decision, review in _stream(400):
        pool = bp.precedents_from_rows(book.rows, book.lens.identity)
        bands, _ = bp.bands_for(fields, profile)
        plain = bp.evaluate(bands, bp.outcome_of({"decision": decision}, profile),
                            review, pool, profile)
        assert book.decide(fields, decision, review) == plain
        statuses.add(plain["status"])
    assert statuses == {bp.STATUS_CONSISTENT, bp.STATUS_BREAK_UNEXPLAINED,
                        bp.STATUS_BREAK_ACKNOWLEDGED, bp.STATUS_EXCEPTION_UNEXPLAINED,
                        bp.STATUS_EXCEPTION_ACKNOWLEDGED}
    # and the replay, which never uses the index, agrees with every row
    assert bp.recheck_rows(book.rows, book.lens.identity, profile) == {
        "ok": True, "checked": 400, "mismatches": []}


def test_index_keeps_only_the_frontier_of_each_side():
    index = bp.PrecedentIndex("regulatory:x:1", PROFILE)
    weak = {"credit_score": 1, "dti": 2, "ltv": 2}
    strong = {"credit_score": 4, "dti": 0, "ltv": 0}
    for n in range(50):
        for bands, outcome in ((strong, bp.OUTCOME_FAVOURABLE), (weak, bp.OUTCOME_FAVOURABLE),
                               (weak, bp.OUTCOME_ADVERSE), (strong, bp.OUTCOME_ADVERSE)):
            index.add({"hash": f"{outcome}-{n}-{bands['dti']}", "bands": bands,
                       "outcome": outcome, "binding": True})
    assert len(index.entries) == 200
    assert len(index._favourable) == 1 and len(index._adverse) == 1
    # the weakest approval and the strongest refusal are what bind
    assert index.assess(weak, bp.OUTCOME_ADVERSE, None)["against_count"] == 50
    assert index.assess(strong, bp.OUTCOME_ADVERSE, None)["against_count"] == 100


def test_index_reads_only_what_it_has_not_seen():
    book = Book()
    asked = []
    read = book.lens._source

    def source(limit):
        asked.append(limit)
        return read(limit)

    book.lens._source = source
    for _ in range(100):
        book.decide(MIDDLE, "approve")
    # first use reads the (empty) record once; after that, one small read each
    assert asked == [bp.PrecedentIndex.FIRST_BATCH] * 100
    assert PROFILE["pool_limit"] not in asked

    # rows written by someone else, more than one batch of them
    for n in range(150):
        book.rows.append({"current_hash": f"other-{n}", "output": copy.deepcopy(
            book.rows[0]["output"])})
    del asked[:]
    assert book.decide(MIDDLE, "approve")["pool_size"] == 250
    assert asked == [32, 128, 512]


def test_index_is_rebuilt_when_the_record_changes_underneath_it():
    book = Book()
    for _ in range(5):
        book.decide(MIDDLE, "approve")
    assert book.decide(STRONG, "deny")["against_count"] == 5
    del book.rows[2:]                          # the row it last saw is gone
    entry = book.decide(STRONG, "deny")
    assert entry["pool_size"] == 2 and entry["against"] == ["h0", "h1"]


def test_a_full_pool_stops_comparing_out_loud_and_drops_nothing():
    profile = dict(copy.deepcopy(PROFILE), pool_limit=3)
    book = Book(profile)
    book.decide(MIDDLE, "approve")
    book.decide(WEAK, "deny")
    assert book.decide(STRONG, "deny")["against"] == ["h0"]       # third: still compared
    material = book.material(STRONG, "deny", subject="app-4")
    full = book.lens.annotate(material)
    assert full == {"status": bp.STATUS_NOT_COMPARABLE, "binding": False,
                    "not_comparable_because": "pool_limit_reached", "pool_size": 3}
    [finding] = book.lens.review(material)
    assert finding.classification == "precedent_not_comparable"
    assert finding.evidence["not_comparable_because"] == "pool_limit_reached"
    # the oldest precedent is still what binds: nothing slid out of a window
    assert [p["hash"] for p in book.lens._index.entries] == ["h0", "h1", "h2"]
    assert bp.recheck_rows(book.rows, book.lens.identity, profile)["ok"] is True


def test_the_finding_and_the_sealed_entry_are_one_assessment():
    book = Book()
    book.decide(MIDDLE, "approve")
    material = book.material(STRONG, "deny")
    reads = book.reads
    entry = book.lens.annotate(material)       # what the deck does: entry, then findings
    [finding] = book.lens.review(book.material(STRONG, "deny"))
    assert book.reads == reads + 1
    assert finding.evidence["against"] == entry["against"] == ["h0"]

    # an entry kept from before another decision landed is not reused
    book.lens.annotate(material)
    book.decide(MIDDLE, "approve")
    reads = book.reads
    [finding] = book.lens.review(material)
    assert book.reads == reads + 1
    assert finding.evidence["against_count"] == 2


# --- the boundary ------------------------------------------------------------

def test_lens_is_not_registered_for_any_worker_to_insert():
    assert not any("binding_precedent" in module for module, _ in LENSES.values())
